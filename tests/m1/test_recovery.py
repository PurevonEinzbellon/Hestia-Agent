import shutil
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import checkpoint
from hestia_core.bootstrap import open_book, open_core
from hestia_core.domain.reminder import Notice
from tests.m1.test_book import rows
from tests.support.fixtures import ACTOR, FakeClock, FakeReceiver, migration_files
from tests.support.fixtures import CANCEL as OLD_CANCEL
from tests.support.promises import CANCEL, USER, action, alarm

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("point", "code"),
    [
        ("before_admit", 71),
        ("after_admit", 72),
        ("before_transfer", 73),
        ("after_transfer", 74),
        ("before_receipt", 75),
    ],
)
async def test_kill(point: str, code: int, tmp_path: Path) -> None:
    path = Path(__file__).resolve().parents[1] / "support/interrupt_book.py"
    process = subprocess.run(
        [sys.executable, "-IB", path, point], cwd=tmp_path, timeout=10, capture_output=True
    )
    assert process.returncode == code, process.stderr
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=FakeClock(), submit=sink.append) as book:
        assert not book.store.quarantined
        assert bool(await rows(book)) == (code != 71)
        await book.handle(USER, alarm())
        await book.tick()
        assert len(sink) == int(code < 73)
        n = (await rows(book))[0]["notices"][0]
        assert n["result"] == "unknown"
        if code >= 74:
            op = (tmp_path / "receiver").read_text()
            assert op == n["operation"]
            assert await book.observe(op, "visible")
        else:
            assert not (tmp_path / "receiver").exists()


async def test_migrate_interrupt_and_older_reader_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeClock()
    async with open_core(tmp_path, clock=clock, receiver=FakeReceiver()) as core:
        await core.handle(ACTOR, OLD_CANCEL)
    path = tmp_path / "core.sqlite3"
    with monkeypatch.context() as m:
        m.setattr(checkpoint, "files", migration_files(tmp_path))
        script = tmp_path / "resources/migrations/002_local.sql"
        script.parent.mkdir(parents=True)
        script.write_text("CREATE TABLE bogus(id); BAD SQL;")
        with pytest.raises(sqlite3.Error):
            async with open_book(tmp_path, clock=clock, submit=lambda n: None):
                pytest.fail()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (1,)
        assert not db.execute("SELECT name FROM sqlite_schema WHERE name='bogus'").fetchone()
    async with open_book(tmp_path, clock=clock, submit=lambda n: None) as book:
        await book.handle(USER, alarm())
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match="incompatible_database"):
        async with open_core(tmp_path, clock=clock, receiver=FakeReceiver()):
            pytest.fail()
    assert path.read_bytes() == original
    snapshots = list(tmp_path.glob("before-v2-*.sqlite3"))
    assert len(snapshots) == 2
    for file in (path, *snapshots):
        with closing(sqlite3.connect(file)) as db:
            assert db.execute("SELECT count(*) FROM controls").fetchone() == (1,)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA user_version=99")
    original = path.read_bytes()
    with pytest.raises(RuntimeError, match="incompatible_database"):
        async with open_book(tmp_path, clock=clock, submit=lambda n: None):
            pytest.fail()
    assert path.read_bytes() == original


@pytest.mark.parametrize("damage", ["missing_row", "short_token"])
async def test_incomplete_checkpoint_stops_reopen(tmp_path: Path, damage: str) -> None:
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=FakeClock(), submit=sink.append) as book:
        await book.handle(USER, alarm())
    with closing(sqlite3.connect(tmp_path / "core.sqlite3", autocommit=True)) as db:
        if damage == "missing_row":
            db.execute("DELETE FROM service")
        else:
            db.execute("UPDATE service SET checkpoint='short'")
    with pytest.raises(RuntimeError, match="incomplete_checkpoint"):
        async with open_book(tmp_path, clock=FakeClock(), submit=sink.append):
            pytest.fail("incomplete checkpoint accepted")
    assert not sink


@pytest.mark.parametrize("point", ["cancel", "transfer", "missing"])
async def test_restore_and_independent_stop(tmp_path: Path, point: str) -> None:
    path = tmp_path / "core.sqlite3"
    backup = tmp_path / "old"
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=FakeClock(), submit=sink.append) as book:
        await book.handle(USER, alarm())
    shutil.copyfile(path, backup)
    async with open_book(tmp_path, clock=FakeClock(), submit=sink.append) as book:
        if point == "transfer":
            await book.tick()
        elif point == "cancel":
            await book.handle(USER, CANCEL)
    if point == "missing":
        (tmp_path / "control.head").unlink()
    shutil.copyfile(backup, path)
    for _ in range(2):
        async with open_book(tmp_path, clock=FakeClock(), submit=sink.append) as book:
            assert (await book.snapshot(USER))["isolated"]
            with pytest.raises(ValueError, match="restore_isolated"):
                await book.handle(USER, action("release", "g"))
            await book.tick()
            await book.handle(USER, CANCEL)
            assert (await rows(book))[0]["status"] == "cancelled"
    assert len(sink) == (1 if point == "transfer" else 0)
