"""Fail closed when an old database is substituted for the live schedule."""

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

    def current(self, db: sqlite3.Connection) -> bool:
        value = token(db)
        return matches(self.local, value) and matches(self.witness, value)

    def publish(self, value: str) -> None:
        # Publish outside the restorable profile first. A torn update isolates
        # the old snapshot even if its entire profile is put back afterwards.
        persist(self.witness, value)
        persist(self.local, value)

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


def migrate(db: sqlite3.Connection, path: Path, script_name: str, *, backup: bool) -> None:
    if backup:
        destination = path.parent / f"before-v{int(script_name[:3])}-{uuid4().hex}.sqlite3"
        with closing(sqlite3.connect(destination, autocommit=True)) as snap:
            if script_name == "004_restore_guard.sql":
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
