"""Single-owner SQLite connection. No awaits inside transactions or the handoff boundary."""

import asyncio
import fcntl
import sqlite3
from collections.abc import AsyncGenerator, Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from hestia_core.adapters.sqlite import checkpoint
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.application.ports import Ledger


def _rollback(db: sqlite3.Connection) -> None:
    if db.in_transaction:
        db.execute("ROLLBACK")


def _initialize(db: sqlite3.Connection, heads: checkpoint.Heads | None = None) -> bool:
    version = db.execute("PRAGMA user_version").fetchone()[0]
    initial_version = version
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
    if heads and version < 2 and (heads.local.exists() or heads.witness.exists()):
        raise RuntimeError("stale_database")
    if version in (5, 6) and heads:
        if "memory_items" not in tables:
            raise RuntimeError("incomplete_database")
        tables.remove("memory_items")
        if version == 6:
            required_memory_tables = {
                "memory_dependencies",
                "memory_source_fences",
                "memory_revision_fences",
                "memory_capture_settings",
            }
            if not required_memory_tables <= tables:
                raise RuntimeError("incomplete_database")
            tables -= required_memory_tables
    if version in (3, 4, 5, 6) and heads:
        if not {"turns", "model_attempts"} <= tables:
            raise RuntimeError("incomplete_database")
        tables -= {"turns", "model_attempts"}
    if version in (2, 3, 4, 5, 6) and heads:
        if not checkpoint.TABLES <= tables:
            raise RuntimeError("incomplete_database")
        tables -= checkpoint.TABLES
    elif (version == 0 and tables) or version not in (0, 1):
        raise RuntimeError("incompatible_database")
    if version and tables != {"commands", "intents", "controls", "revoked"}:
        raise RuntimeError("incomplete_database")
    mode = db.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    db.execute("PRAGMA foreign_keys=ON")
    db.execute("PRAGMA synchronous=FULL")
    db.execute("PRAGMA secure_delete=ON")
    if (
        mode != "wal"
        or db.execute("PRAGMA foreign_keys").fetchone()[0] != 1
        or db.execute("PRAGMA synchronous").fetchone()[0] != 2
    ):
        raise RuntimeError("invalid_sqlite_settings")
    if version == 0:
        script = files("hestia_core").joinpath("resources/migrations/001_requests.sql")
        db.execute("BEGIN IMMEDIATE")
        try:
            db.executescript(script.read_text(encoding="utf-8"))
            db.execute("COMMIT")
        except BaseException:
            _rollback(db)
            raise
    if (
        db.execute("PRAGMA foreign_key_check").fetchone()
        or db.execute("PRAGMA quick_check").fetchone()[0] != "ok"
    ):
        raise RuntimeError("database_integrity")
    # A torn logical record can pass SQLite's file and foreign key checks.
    broken = db.execute("""
        SELECT 1 FROM commands c LEFT JOIN controls b
          ON b.principal=c.principal AND b.control_id=c.request_id
        WHERE (c.kind='cancel_request') != (b.control_id IS NOT NULL)
           OR (c.kind='cancel_request' AND (
              json_array_length(c.receipts)!=1
              OR json_extract(c.receipts,'$[0].target_request_id') IS NOT b.target
              OR json_extract(c.receipts,'$[0].intent_id') IS NOT b.selected
              OR json_extract(c.receipts,'$[0].control_epoch') IS NOT b.epoch))
           OR (c.kind='create_request' AND (
              NOT EXISTS (SELECT 1 FROM intents i WHERE i.principal=c.principal AND i.request_id=c.request_id)
              OR json_array_length(c.receipts) !=
                (SELECT count(task_id) FROM intents i WHERE i.principal=c.principal AND i.request_id=c.request_id)))
        UNION ALL
        SELECT 1 FROM intents WHERE state='submitted' AND (
            json_extract(unknown_receipt,'$.attempt_id') IS NOT attempt_id
            OR json_extract(unknown_receipt,'$.operation_id') IS NOT operation_id
            OR (completion IS NOT NULL AND (
                json_extract(completion,'$.attempt_id') IS NOT attempt_id
                OR json_extract(completion,'$.operation_id') IS NOT operation_id)))
        LIMIT 1
    """).fetchone()
    if broken:
        raise RuntimeError("incomplete_ledger")
    if not heads:
        return False
    if version < 2:
        checkpoint.upgrade(db, heads.local, backup=version == 1)
    checkpoint.check(db)
    if version < 3:
        checkpoint.conversation(db, heads.local, backup=version == 2)
    if version < 4 and not heads.enroll(db, backup=version == 3):
        return True
    if not heads.current(db):
        if version == 6:
            heads.merge_memory_revocations(db, trusted=False)
        return True
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if version < 5:
        checkpoint.memory(db, heads.local, backup=version == 4)
        version = db.execute("PRAGMA user_version").fetchone()[0]
    if 5 <= version < 6:
        checkpoint.memory_dependencies(
            db, heads.local, backup=version == 5 and initial_version == 5
        )
    if db.execute("PRAGMA user_version").fetchone()[0] == 6:
        # Version 6 introduced the external, body-free memory manifest. It may
        # be bootstrapped once during an authenticated migration, but a missing
        # manifest on an already-v6 profile is evidence loss, not an invitation
        # to recreate the witness from the database it is meant to protect.
        if not heads.merge_memory_revocations(db, trusted=initial_version < 6):
            return True
        incomplete_memory = db.execute(
            """SELECT 1 FROM memory_items m LEFT JOIN memory_dependencies d
                 ON d.principal=m.principal AND d.memory_id=m.memory_id
               WHERE d.memory_id IS NULL OR d.revision!=m.revision OR
                 (m.body IS NOT NULL AND (d.active!=1 OR d.source_id IS NOT json_extract(m.body,'$.fact_source')
                   OR d.source_revision IS NULL)) OR
                 (m.body IS NULL AND (d.active!=0 OR d.source_id IS NOT NULL OR d.source_revision IS NOT NULL))
               UNION ALL
               SELECT 1 FROM memory_dependencies d JOIN memory_source_fences f
                 ON f.principal=d.principal AND f.source_id=d.source_id
               WHERE d.active=1
               UNION ALL
               SELECT 1 FROM memory_revision_fences f JOIN memory_items m
                 ON m.principal=f.principal AND m.memory_id=f.memory_id
               WHERE m.revision<f.revision OR (f.deleted=1 AND m.body IS NOT NULL)
               LIMIT 1"""
        ).fetchone()
        if incomplete_memory:
            raise RuntimeError("incomplete_memory")
    return not heads.current(db)


class _Writer:
    def __init__(self, pool: ThreadPoolExecutor, heads: checkpoint.Heads | None) -> None:
        self._heads = heads
        self.quarantined = False
        self._pool = pool
        self._slots = asyncio.Semaphore(64)
        self._db: sqlite3.Connection | None = None

    def start(self, path: Path) -> None:
        self._db = sqlite3.connect(path, timeout=0.5, autocommit=True)
        self._db.row_factory = sqlite3.Row
        self.quarantined = _initialize(self._db, self._heads)

    def stop(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def _run[T](self, change: Callable[[Ledger], T], after_commit: Callable[[T], None] | None) -> T:
        db = self._db
        if db is None:
            raise RuntimeError("writer_closed")
        db.execute("BEGIN IMMEDIATE")
        try:
            if self._heads and not self.quarantined and not self._heads.current(db):
                self.quarantined = True
            before = db.total_changes
            ledger = SqlLedger(db)
            result = change(ledger)
            if self._heads and not self.quarantined and db.total_changes != before:
                # Publish the fence FIRST. An interruption in this small gap must
                # quarantine, never authorise an old copy to produce new effects.
                self.quarantined = True
                value = uuid4().hex
                db.execute("UPDATE service SET checkpoint=?", (value,))
                if ledger.memory_revocations_changed:
                    self._heads.publish_memory_revocations(db)
                self._heads.publish(value)
                db.execute("COMMIT")
                self.quarantined = False
            else:
                db.execute("COMMIT")
        except BaseException:
            _rollback(db)
            raise
        if after_commit:
            after_commit(result)
        return result

    async def transaction[T](
        self, change: Callable[[Ledger], T], after_commit: Callable[[T], None] | None = None
    ) -> T:
        async with self._slots:
            # Cancelling a waiter is not a business cancellation. Drain a started
            # transaction before releasing its slot; retry by the original identity.
            future = asyncio.get_running_loop().run_in_executor(
                self._pool, self._run, change, after_commit
            )
            try:
                return await asyncio.shield(future)
            except asyncio.CancelledError:
                await asyncio.gather(future, return_exceptions=True)
                raise


@asynccontextmanager
async def open_writer(
    directory: Path, *, reminders: bool = False, witness: Path | None = None
) -> AsyncGenerator[_Writer]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "core.lock").open("a+b") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("profile_in_use") from None
        loop = asyncio.get_running_loop()
        with ThreadPoolExecutor(max_workers=1, thread_name_prefix="hestia-writer") as pool:
            heads = (
                checkpoint.Heads(directory / "control.head", witness or directory / "restore.head")
                if reminders
                else None
            )
            writer = _Writer(pool, heads)
            try:
                await loop.run_in_executor(pool, writer.start, directory / "core.sqlite3")
                yield writer
            finally:
                await asyncio.shield(loop.run_in_executor(pool, writer.stop))
