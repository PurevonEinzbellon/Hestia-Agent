"""Interruption, versioned migration and independent charges on actual SQLite."""

import asyncio
import shutil
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import checkpoint
from hestia_core.bootstrap import open_book, open_core
from hestia_core.domain.conversation import Usage
from tests.m1.test_book import rows
from tests.support.b2 import Fake, opened, say, view
from tests.support.fixtures import FakeClock, FakeReceiver, migration_files
from tests.support.promises import CANCEL, USER, alarm

pytestmark = pytest.mark.asyncio


def legacy_head(heads: checkpoint.Heads, db: sqlite3.Connection, *, backup: bool) -> bool:
    assert not backup and not heads.witness.exists()
    checkpoint.persist(heads.witness, checkpoint.token(db))
    return True


async def test_v2_backup_interrupt_quarantine(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def keep_v2(db: sqlite3.Connection, path: Path, *, backup: bool) -> None:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 2
        assert path.parent == tmp_path and not backup

    path = tmp_path / "core.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(checkpoint, "conversation", keep_v2)
        patch.setattr(checkpoint.Heads, "enroll", legacy_head)
        patch.setattr(checkpoint, "memory", lambda *args, **kwargs: None)
        async with open_book(tmp_path, clock=FakeClock(), submit=lambda n: None) as book:
            await book.handle(USER, alarm())
            await book.tick()
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (2,)
        # The old version had only control.head. Remove the synthetic stand-in.
        (tmp_path / "restore.head").unlink()
    with monkeypatch.context() as patch:
        script = tmp_path / "resources/migrations/003_conversation.sql"
        script.parent.mkdir(parents=True)
        script.write_text("CREATE TABLE partial(x); BAD SQL;")
        patch.setattr(checkpoint, "files", migration_files(tmp_path))
        with pytest.raises(sqlite3.Error):
            async with opened(tmp_path, seed=False):
                pytest.fail()
        with closing(sqlite3.connect(path)) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (2,)
            assert not db.execute("SELECT 1 FROM sqlite_schema WHERE name='partial'").fetchone()
    async with opened(tmp_path, seed=False) as chat:
        assert len((await rows(chat.book))[0]["notices"]) == 1
        await chat.book.handle(USER, CANCEL)
    with pytest.raises(RuntimeError, match="incompatible_database"):
        async with open_core(tmp_path, clock=FakeClock(), receiver=FakeReceiver()):
            pytest.fail()
    backups = list(tmp_path.glob("before-v3-*.sqlite3"))
    assert len(backups) == 2
    shutil.copyfile(backups[0], path)
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined
        with pytest.raises(ValueError, match="restore_isolated"):
            await chat.configure(USER, chat.epoch, "main", Fake())
        await chat.book.handle(USER, CANCEL)


async def test_crash_after_write_does_not_restore_grant_or_retry(tmp_path: Path) -> None:
    model = Fake()
    model.release.clear()
    async with opened(tmp_path, model) as chat:
        cmd = say(chat, "r", "讲一个春天的故事")
        receipt = await chat.submit(USER, cmd)
        await asyncio.wait_for(model.sent.wait(), 2)
        record = (await view(chat))["usage"][0]
        assert record["sent"] and record["held"] > 0
    path = tmp_path / "core.sqlite3"
    old = tmp_path / "copy"
    shutil.copyfile(path, old)
    async with opened(tmp_path, seed=False) as chat:
        assert not chat.grants and (await view(chat))["turns"][0]["status"] == "interrupted"
        assert (await view(chat))["usage"][0]["held"] == record["held"]
        await chat.configure(USER, chat.epoch, "main", Fake())
        assert await chat.submit(USER, cmd) == receipt and not chat.jobs
        await chat.correct(record["attempt_id"], 2, Usage(19, 5), 77, "USD")
    async with opened(tmp_path, seed=False) as chat:
        assert (await view(chat))["usage"][0]["micros"] == 77
    shutil.copyfile(old, path)
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined
        with pytest.raises(ValueError, match="restore_isolated"):
            await chat.submit(USER, say(chat, "again", "讲个故事"))
        assert not chat.jobs


@pytest.mark.parametrize("damage", ["database", "pair", "anchor_missing", "anchor_invalid"])
async def test_restore_hides_untrusted_dialogue_and_never_resigns(
    tmp_path: Path, damage: str
) -> None:
    profile = tmp_path / "live"
    db = profile / "core.sqlite3"
    head = profile / "control.head"
    anchor = profile / "restore.head"
    async with opened(profile, Fake(), seed=False) as chat:
        await chat.submit(USER, say(chat, "a", "合成旧对话"))
        await asyncio.gather(*chat.jobs)
        await chat.book.handle(USER, alarm())
    original = db.read_bytes()
    old = head.read_bytes()
    async with opened(profile, seed=False) as chat:
        await chat.book.handle(USER, CANCEL)
    if damage in ("database", "pair"):
        db.write_bytes(original)
        if damage == "pair":
            head.write_bytes(old)
    elif damage == "anchor_missing":
        anchor.unlink()
    else:
        anchor.write_bytes(b"\xff" * 32)
    for _ in range(2):
        async with opened(profile, seed=False) as chat:
            assert chat.book.store.quarantined
            state = await view(chat)
            assert state["turns"] == state["usage"] == [] and not state["grants"]
            assert "合成旧对话" not in str(state)
            with pytest.raises(ValueError, match="restore_isolated"):
                await chat.configure(USER, chat.epoch, "main", Fake())
            await chat.book.handle(USER, CANCEL)
            assert (await rows(chat.book))[0]["status"] == "cancelled"
    if damage == "anchor_missing":
        assert not anchor.exists()


async def test_profile_rewind_independent_witness(tmp_path: Path) -> None:
    directory = tmp_path / "profile"
    guard = tmp_path / "outside.head"
    sink: list[object] = []
    async with open_book(directory, clock=FakeClock(), submit=sink.append, witness=guard) as book:
        await book.handle(USER, alarm())
    shutil.copytree(directory, tmp_path / "before")
    async with open_book(directory, clock=FakeClock(), submit=sink.append, witness=guard) as book:
        await book.handle(USER, CANCEL)
    latest = guard.read_bytes()
    directory.rename(tmp_path / "after")
    (tmp_path / "before").rename(directory)
    async with open_book(directory, clock=FakeClock(), submit=sink.append, witness=guard) as book:
        assert book.store.quarantined
        await book.tick()
        assert not sink and guard.read_bytes() == latest


async def test_missing_witness_during_service_prevents_dispatch(tmp_path: Path) -> None:
    model = Fake()
    model.ready.clear()
    async with opened(tmp_path, model, seed=False) as chat:
        await chat.submit(USER, say(chat, "a", "合成正文"))
        await asyncio.wait_for(model.before.wait(), 2)
        (tmp_path / "restore.head").unlink()
        model.ready.set()
        await asyncio.gather(*chat.jobs)
        assert chat.book.store.quarantined and not model.prompts
        assert (await view(chat))["turns"] == []


async def test_v3_upgrade_failure_and_scoped_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = Fake()
    path = tmp_path / "core.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(checkpoint.Heads, "enroll", legacy_head)
        patch.setattr(checkpoint, "memory", lambda *args, **kwargs: None)
        async with opened(tmp_path, model, seed=False) as chat:
            await chat.submit(USER, say(chat, "q", "sample-only-transcript"))
            await asyncio.gather(*chat.jobs)
            await chat.book.handle(USER, alarm())
    anchor = tmp_path / "restore.head"
    anchor.unlink()
    old = path.read_bytes()
    with monkeypatch.context() as patch:
        broken = tmp_path / "resources/migrations/004_restore_guard.sql"
        broken.parent.mkdir(parents=True)
        broken.write_text("PRAGMA user_version=4; INVALID;")
        patch.setattr(checkpoint, "files", migration_files(tmp_path))
        with pytest.raises(sqlite3.Error):
            async with opened(tmp_path, seed=False):
                pytest.fail("broken guard migration accepted")
    assert not anchor.exists()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (3,)
        assert db.execute("SELECT count(*) FROM turns").fetchone() == (1,)
    for _ in range(2):
        async with opened(tmp_path, seed=False) as chat:
            state = await view(chat)
            assert not chat.book.store.quarantined and not state["grants"]
            assert state["turns"][0]["text"] == "sample-only-transcript"
            assert len(state["usage"]) == len(await rows(chat.book)) == 1
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (6,)
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        assert {
            "memory_items",
            "memory_dependencies",
            "memory_source_fences",
            "memory_revision_fences",
            "memory_capture_settings",
        } <= tables
    assert (tmp_path / "restore.head.memory.json").is_file()
    snapshots = list(tmp_path.glob("before-v4-*.sqlite3"))
    assert len(snapshots) == 2
    for snapshot in snapshots:
        assert b"sample-only-transcript" not in snapshot.read_bytes()
        with closing(sqlite3.connect(snapshot)) as db:
            assert db.execute("SELECT count(*) FROM turns").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM model_attempts").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM reminders").fetchone() == (1,)
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    path.write_bytes(old)
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined and not (await view(chat))["turns"]


async def test_torn_checkpoint_write_fails_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = checkpoint.persist

    def interrupt(path: Path, value: str) -> None:
        if path.name == "control.head":
            raise OSError("simulated interruption")
        original(path, value)

    async with opened(tmp_path, seed=False) as chat:
        with monkeypatch.context() as patch:
            patch.setattr(checkpoint, "persist", interrupt)
            with pytest.raises(OSError, match="simulated interruption"):
                await chat.book.handle(USER, alarm())
        assert chat.book.store.quarantined
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined
        assert not await rows(chat.book)
