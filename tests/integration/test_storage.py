"""G07: SQLite faults, process boundaries and externally visible receipts."""

import asyncio
import json
import sqlite3
import subprocess
import sys
import threading
from contextlib import closing
from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import writer
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.bootstrap import open_core
from hestia_core.domain.control import Delivery, Key, Message
from tests.support.fixtures import (
    ACTOR,
    CANCEL,
    CREATE,
    QUERY,
    FakeClock,
    FakeReceiver,
    migration_files,
)

pytestmark = pytest.mark.asyncio
PROBE = Path(__file__).resolve().parents[1] / "support/crash_probe.py"


def inspect(directory: Path) -> sqlite3.Connection:
    path = directory / "core.sqlite3"
    return sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, autocommit=True)


async def test_commit_barrier_and_single_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready, release = threading.Event(), threading.Event()
    clock, receiver = FakeClock(), FakeReceiver()
    workers = set[int]()

    class BarrierLedger(SqlLedger):
        def save_receipts(self, key: Key, receipts: tuple[Message, ...]) -> None:
            workers.add(threading.get_ident())
            assert self._db.autocommit is True and self._db.in_transaction
            for pragma, expected in (
                ("foreign_keys", 1),
                ("synchronous", 2),
                ("journal_mode", "wal"),
            ):
                assert self._db.execute(f"PRAGMA {pragma}").fetchone()[0] == expected
            super().save_receipts(key, receipts)
            ready.set()
            assert release.wait(timeout=5)

    monkeypatch.setattr(writer, "SqlLedger", BarrierLedger)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        with pytest.raises(RuntimeError, match="profile_in_use"):
            async with open_core(tmp_path, clock=clock, receiver=receiver):
                pytest.fail("second writer acquired profile")
        task = asyncio.create_task(core.handle(ACTOR, CREATE))
        try:
            assert await asyncio.to_thread(ready.wait, 5)
            assert not task.done()
            with closing(inspect(tmp_path)) as db:
                assert db.execute("SELECT count(*) FROM commands").fetchone() == (0,)
                assert db.execute("SELECT count(*) FROM intents").fetchone() == (0,)
        finally:
            release.set()
        accepted = await task
        assert accepted.receipts
        await core.handle(ACTOR, QUERY)
        assert len(workers) == 1 and threading.get_ident() not in workers
        with closing(inspect(tmp_path)) as db:
            row = db.execute(
                "SELECT occurred_at,original_offset,received_at FROM commands WHERE kind='create_request'"
            ).fetchone()
            assert row == ("2026-12-22T00:00:00Z", "+0800", "2026-12-22T00:06:00Z")


@pytest.mark.parametrize("command", [CREATE, CANCEL], ids=["create", "control"])
async def test_commit_denied_rolls_back_everything(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: bytes
) -> None:
    clock, receiver = FakeClock(), FakeReceiver()

    def deny_commit(action: int, arg: str | None, *_: object) -> int:
        if action == sqlite3.SQLITE_TRANSACTION and arg == "COMMIT":
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    class DeniedLedger(SqlLedger):
        def save_receipts(self, key: Key, receipts: tuple[Message, ...]) -> None:
            super().save_receipts(key, receipts)
            self._db.set_authorizer(deny_commit)

    with monkeypatch.context() as patch:
        patch.setattr(writer, "SqlLedger", DeniedLedger)
        async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
            with pytest.raises(sqlite3.DatabaseError, match="not authorized"):
                await core.handle(ACTOR, command)
            with closing(inspect(tmp_path)) as db:
                for table in ("commands", "controls", "intents"):
                    assert db.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        assert (await core.handle(ACTOR, CREATE)).intents[0].state == "pending"
        assert await core.handoff(ACTOR, "request-01", "intent-01")
        assert len(receiver.received) == 1


async def test_write_failure_never_calls_receiver(tmp_path: Path) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        accepted = await core.handle(ACTOR, CREATE)
    with closing(sqlite3.connect(tmp_path / "core.sqlite3", autocommit=True)) as db:
        db.execute("""CREATE TRIGGER stop_write BEFORE UPDATE OF attempt_id ON intents
                      BEGIN SELECT RAISE(ABORT,'injected'); END""")
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            await core.handoff(ACTOR, "request-01", "intent-01")
        assert receiver.received == []
        assert await core.handle(ACTOR, QUERY) == accepted
    with closing(sqlite3.connect(tmp_path / "core.sqlite3", autocommit=True)) as db:
        db.execute("DROP TRIGGER stop_write")
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        result = await core.handoff(ACTOR, "request-01", "intent-01")
        assert result and result.operation_id == accepted.intents[0].operation_id


@pytest.mark.parametrize(("point", "exit_code"), [("before", 41), ("after", 42), ("handoff", 43)])
async def test_abrupt_exit_and_recovery(tmp_path: Path, point: str, exit_code: int) -> None:
    process = subprocess.run(
        [sys.executable, "-IB", PROBE, point],
        cwd=tmp_path,
        timeout=15,
        input=CREATE if point == "handoff" else CANCEL,
        capture_output=True,
        check=False,
    )
    assert process.returncode == exit_code, process.stderr
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        snapshot = await core.handle(ACTOR, QUERY)
        created = await core.handle(ACTOR, CREATE)
        if point == "before":
            assert not snapshot.blocks and created.intents[0].state == "pending"
            assert await core.handoff(ACTOR, "request-01", "intent-01")
            return
        if point == "after":
            assert snapshot.blocks and created.intents[0].state == "blocked"
            assert len((await core.handle(ACTOR, CANCEL)).blocks) == 1
        else:
            assert created == snapshot
            effect = snapshot.intents[0].effect
            assert effect and effect["attempt_id"] == process.stdout.decode()
            assert effect["effect_status"] == "effect_unknown"
        assert await core.handoff(ACTOR, "request-01", "intent-01") is None
        assert not receiver.received


async def test_lost_ack_after_local_commit(tmp_path: Path) -> None:
    clock = FakeClock()

    class LostAck(FakeReceiver):
        def accept(self, delivery: Delivery) -> None:
            with closing(inspect(tmp_path)) as db:
                row = db.execute("SELECT attempt_id, unknown_receipt FROM intents").fetchone()
                assert row[0] == delivery.attempt_id
                assert json.loads(row[1])["effect_status"] == "effect_unknown"
            super().accept(delivery)
            raise TimeoutError("lost_ack")

    receiver = LostAck()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        await core.handle(ACTOR, CREATE)
        with pytest.raises(TimeoutError):
            await core.handoff(ACTOR, "request-01", "intent-01")
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        assert await core.handoff(ACTOR, "request-01", "intent-01") is None
        assert len(receiver.received) == 1
        assert (await core.handle(ACTOR, QUERY)).intents[0].delivery == receiver.received[0]


async def test_migration_failure_reopens_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = tmp_path / "resources/migrations/001_requests.sql"
    broken.parent.mkdir(parents=True)
    broken.write_text("CREATE TABLE partial(id INTEGER); INVALID SQL;")
    clock, receiver = FakeClock(), FakeReceiver()
    with monkeypatch.context() as patch:
        patch.setattr(writer, "files", migration_files(tmp_path))
        with pytest.raises(sqlite3.OperationalError):
            async with open_core(tmp_path, clock=clock, receiver=receiver):
                pytest.fail("invalid migration accepted")
    with closing(inspect(tmp_path)) as db:
        assert db.execute("SELECT count(*) FROM sqlite_schema").fetchone() == (0,)
        assert db.execute("PRAGMA user_version").fetchone() == (0,)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        assert (await core.handle(ACTOR, CREATE)).receipts
    with closing(inspect(tmp_path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)


@pytest.mark.parametrize(
    "damage", ["PRAGMA user_version=2", "DELETE FROM controls", "DROP TABLE revoked"]
)
async def test_refuse_incompatible_or_torn_database(tmp_path: Path, damage: str) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        await core.handle(ACTOR, CANCEL)
    path = tmp_path / "core.sqlite3"
    with closing(sqlite3.connect(path, autocommit=True)) as db:
        db.execute(damage)
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match="incompatible_database|incomplete_"):
        async with open_core(tmp_path, clock=clock, receiver=receiver):
            pytest.fail("damaged database accepted")
    assert path.read_bytes() == original and not receiver.received
