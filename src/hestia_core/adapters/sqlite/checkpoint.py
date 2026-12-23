"""Fail closed when an old database is substituted for the live schedule."""

import json
import os
import sqlite3
import tempfile
from contextlib import closing
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from uuid import uuid4

from hestia_core.adapters.sqlite.ledger import SqlLedger

TABLES = {"reminders", "notices", "service"}


def token(db: sqlite3.Connection) -> str:
    row = db.execute("SELECT checkpoint FROM service WHERE singleton=1").fetchone()
    value = row[0] if row else None
    if (
        not isinstance(value, str)
        or len(value) != 32
        or any(c not in "0123456789abcdef" for c in value)
    ):
        raise RuntimeError("incomplete_checkpoint")
    return value


def matches(path: Path, value: str) -> bool:
    try:
        if path.is_symlink() or not path.is_file():
            return False
        with path.open("rb") as stream:
            return stream.read(33) == value.encode("ascii")
    except OSError:
        return False


def persist(path: Path, value: str) -> None:
    handle, name = tempfile.mkstemp(dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(value.encode("ascii"))
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class Heads:
    local: Path
    witness: Path

    @property
    def memory_manifest(self) -> Path:
        return Path(str(self.witness) + ".memory.json")

    def current(self, db: sqlite3.Connection) -> bool:
        value = token(db)
        return matches(self.local, value) and matches(self.witness, value)

    def publish(self, value: str) -> None:
        # Publish outside the restorable profile first. A torn update isolates
        # the old snapshot even if its entire profile is put back afterwards.
        persist(self.witness, value)
        persist(self.local, value)

    def publish_memory_revocations(self, db: sqlite3.Connection) -> None:
        revisions = [
            {
                "principal": principal,
                "memory_id": memory_id,
                "revision": revision,
                "deleted": bool(deleted),
                "changed_at": changed_at,
            }
            for principal, memory_id, revision, deleted, changed_at in db.execute(
                "SELECT principal,memory_id,revision,deleted,changed_at FROM memory_revision_fences"
            )
        ]
        by_key = {(row["principal"], row["memory_id"]): row for row in revisions}
        for principal, memory_id, revision, changed_at in db.execute(
            "SELECT principal,memory_id,revision,changed_at FROM memory_items WHERE body IS NULL"
        ):
            current = by_key.get((principal, memory_id))
            if current is None:
                by_key[(principal, memory_id)] = {
                    "principal": principal,
                    "memory_id": memory_id,
                    "revision": revision,
                    "deleted": True,
                    "changed_at": changed_at,
                }
            else:
                current["revision"] = max(int(current["revision"]), revision)
                current["deleted"] = True
                current["changed_at"] = max(int(current["changed_at"]), changed_at)
        sources = [
            {"principal": principal, "source_id": source_id, "blocked_at": blocked_at}
            for principal, source_id, blocked_at in db.execute(
                "SELECT principal,source_id,blocked_at FROM memory_source_fences"
            )
        ]
        payload = json.dumps(
            {"schema": 1, "revisions": list(by_key.values()), "sources": sources},
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        )
        persist(self.memory_manifest, payload)

    def merge_memory_revocations(self, db: sqlite3.Connection, *, trusted: bool) -> bool:
        """Merge body-free fences from outside the restorable profile, then fail closed."""
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        required = {
            "memory_items",
            "memory_dependencies",
            "memory_source_fences",
            "memory_revision_fences",
        }
        if not required <= tables:
            return False
        path = self.memory_manifest
        if not path.exists() and not path.is_symlink():
            if not trusted:
                return False
            self.publish_memory_revocations(db)
            return True
        if path.is_symlink() or not path.is_file():
            return False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except OSError, UnicodeError, ValueError:
            return False
        if not isinstance(payload, dict) or set(payload) != {"schema", "revisions", "sources"}:
            return False
        if type(payload["schema"]) is not int or payload["schema"] != 1:
            return False
        if not isinstance(payload["revisions"], list) or not isinstance(payload["sources"], list):
            return False
        revisions: list[tuple[str, str, int, bool, int]] = []
        sources: list[tuple[str, str, int]] = []
        try:
            for row in payload["revisions"]:
                if not isinstance(row, dict) or set(row) != {
                    "principal",
                    "memory_id",
                    "revision",
                    "deleted",
                    "changed_at",
                }:
                    return False
                principal, memory_id = row["principal"], row["memory_id"]
                revision, deleted, changed_at = row["revision"], row["deleted"], row["changed_at"]
                if (
                    not isinstance(principal, str)
                    or not principal
                    or not isinstance(memory_id, str)
                    or not memory_id
                    or type(revision) is not int
                    or not 2 <= revision <= 2147483647
                    or type(deleted) is not bool
                    or type(changed_at) is not int
                ):
                    return False
                revisions.append((principal, memory_id, revision, deleted, changed_at))
            for row in payload["sources"]:
                if not isinstance(row, dict) or set(row) != {
                    "principal",
                    "source_id",
                    "blocked_at",
                }:
                    return False
                principal, source_id, blocked_at = (
                    row["principal"],
                    row["source_id"],
                    row["blocked_at"],
                )
                if (
                    not isinstance(principal, str)
                    or not principal
                    or not isinstance(source_id, str)
                    or not source_id
                    or type(blocked_at) is not int
                ):
                    return False
                sources.append((principal, source_id, blocked_at))
        except KeyError, TypeError:
            return False

        db.execute("BEGIN IMMEDIATE")
        try:
            for principal, memory_id, revision, deleted, changed_at in revisions:
                current = db.execute(
                    "SELECT revision,changed_at,body FROM memory_items WHERE principal=? AND memory_id=?",
                    (principal, memory_id),
                ).fetchone()
                must_hide = deleted or current is None or current[0] < revision
                if must_hide:
                    merged_revision = max(revision, current[0] if current else 0)
                    merged_at = max(changed_at, current[1] if current else changed_at)
                    if current is None:
                        db.execute(
                            "INSERT INTO memory_items VALUES (?,?,?,?,NULL)",
                            (principal, memory_id, merged_revision, merged_at),
                        )
                    elif current[2] is not None or current[0] != merged_revision:
                        db.execute(
                            """UPDATE memory_items SET revision=?,changed_at=?,body=NULL
                               WHERE principal=? AND memory_id=?""",
                            (merged_revision, merged_at, principal, memory_id),
                        )
                    db.execute(
                        """INSERT INTO memory_dependencies
                           (principal,memory_id,revision,source_id,source_revision,active)
                           VALUES (?,?,?,NULL,NULL,0)
                           ON CONFLICT(principal,memory_id) DO UPDATE SET
                             revision=MAX(memory_dependencies.revision,excluded.revision),
                             source_id=NULL,source_revision=NULL,active=0""",
                        (principal, memory_id, merged_revision),
                    )
                db.execute(
                    """INSERT INTO memory_revision_fences VALUES (?,?,?,?,?)
                       ON CONFLICT(principal,memory_id) DO UPDATE SET
                         revision=MAX(memory_revision_fences.revision,excluded.revision),
                         deleted=MAX(memory_revision_fences.deleted,excluded.deleted),
                         changed_at=MAX(memory_revision_fences.changed_at,excluded.changed_at)""",
                    (principal, memory_id, revision, int(deleted), changed_at),
                )
            for principal, source_id, blocked_at in sources:
                db.execute(
                    "INSERT INTO memory_source_fences VALUES (?,?,?) ON CONFLICT DO NOTHING",
                    (principal, source_id, blocked_at),
                )
                dependents = db.execute(
                    """SELECT m.memory_id,m.revision,m.changed_at,m.body
                       FROM memory_items m JOIN memory_dependencies d
                         ON d.principal=m.principal AND d.memory_id=m.memory_id
                       WHERE m.principal=? AND d.source_id=? AND d.active=1""",
                    (principal, source_id),
                ).fetchall()
                for memory_id, current_revision, current_at, body in dependents:
                    next_revision = current_revision + int(body is not None)
                    if next_revision > 2147483647:
                        raise RuntimeError("incomplete_memory")
                    next_at = max(current_at, blocked_at)
                    db.execute(
                        "UPDATE memory_items SET revision=?,changed_at=?,body=NULL WHERE principal=? AND memory_id=?",
                        (next_revision, next_at, principal, memory_id),
                    )
                    db.execute(
                        """UPDATE memory_dependencies SET revision=?,source_id=NULL,
                           source_revision=NULL,active=0 WHERE principal=? AND memory_id=?""",
                        (next_revision, principal, memory_id),
                    )
                    db.execute(
                        """INSERT INTO memory_revision_fences VALUES (?,?,?,?,?)
                           ON CONFLICT(principal,memory_id) DO UPDATE SET
                             revision=MAX(memory_revision_fences.revision,excluded.revision),
                             deleted=1,
                             changed_at=MAX(memory_revision_fences.changed_at,excluded.changed_at)""",
                        (principal, memory_id, next_revision, 1, next_at),
                    )
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        return True

    def enroll(self, db: sqlite3.Connection, *, backup: bool) -> bool:
        value = token(db)
        if not matches(self.local, value) or self.witness.exists() or self.witness.is_symlink():
            return False
        migrate(db, self.local, "004_restore_guard.sql", backup=backup)
        # A missing witness on an already upgraded DB is never re-created.
        persist(self.witness, value)
        return True


def upgrade(db: sqlite3.Connection, path: Path, *, backup: bool) -> None:
    migrate(db, path, "002_local.sql", backup=backup)
    persist(path, token(db))


def conversation(db: sqlite3.Connection, path: Path, *, backup: bool) -> None:
    # Never replace the external head when upgrading: an old copy stays quarantined.
    migrate(db, path, "003_conversation.sql", backup=backup)


def memory(db: sqlite3.Connection, path: Path, *, backup: bool) -> None:
    migrate(db, path, "005_memory.sql", backup=backup)


def memory_dependencies(db: sqlite3.Connection, path: Path, *, backup: bool) -> None:
    migrate(db, path, "006_memory_dependencies.sql", backup=backup)


def migrate(db: sqlite3.Connection, path: Path, script_name: str, *, backup: bool) -> None:
    if backup:
        destination = path.parent / f"before-v{int(script_name[:3])}-{uuid4().hex}.sqlite3"
        with closing(sqlite3.connect(destination, autocommit=True)) as snap:
            if script_name in (
                "004_restore_guard.sql",
                "005_memory.sql",
                "006_memory_dependencies.sql",
            ):
                # Do not turn the bounded transcript into an indefinite copy.
                with closing(sqlite3.connect(":memory:", autocommit=True)) as staging:
                    db.backup(staging)
                    staging.execute("DELETE FROM turns")
                    staging.execute("VACUUM")
                    staging.backup(snap)
            else:
                db.backup(snap)
    script = files("hestia_core").joinpath("resources/migrations", script_name)
    db.execute("BEGIN IMMEDIATE")
    try:
        db.executescript(script.read_text(encoding="utf-8"))
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise


def check(db: sqlite3.Connection) -> None:
    # Verify both outbox materialization and the rank that prevents a second dispatch.
    for row in db.execute("SELECT * FROM reminders"):
        task = SqlLedger._read(row)
        if (task.rank >= 0) != bool(
            db.execute(
                "SELECT 1 FROM notices WHERE principal=? AND target=? LIMIT 1",
                (row["principal"], task.target),
            ).fetchone()
        ):
            raise RuntimeError("incomplete_notices")
