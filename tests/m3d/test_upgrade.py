"""An original v5 store has no v6 tables or revocation manifest to merge."""

import json
import sqlite3
from contextlib import closing
from dataclasses import asdict
from importlib.resources import files
from pathlib import Path

import pytest

from hestia_core.domain.memory import Memory
from tests.m3a.test_explicit import endpoint, page
from tests.support.b2 import opened
from tests.support.promises import USER, T

pytestmark = pytest.mark.asyncio
LIVE = "1" * 32
DELETED = "2" * 32


def original_v5(path: Path, *, live: bool = True, deleted: bool = True) -> Path:
    db_path = path / "core.sqlite3"
    scripts = files("hestia_core").joinpath("resources/migrations")
    with closing(sqlite3.connect(db_path, autocommit=True)) as db:
        for name in (
            "001_requests",
            "002_local",
            "003_conversation",
            "004_restore_guard",
            "005_memory",
        ):
            db.executescript(scripts.joinpath(name + ".sql").read_text(encoding="utf-8"))
        (head,) = db.execute("SELECT checkpoint FROM service").fetchone()
        for filename in ("control.head", "restore.head"):
            (path / filename).write_text(head, encoding="ascii")
        if live:
            item = Memory(
                LIVE, 1, "我喜欢合成测试样本", "note", T, "UTC", T, "note", T, "UTC", T, False, True
            )
            db.execute(
                "INSERT INTO memory_items VALUES (?,?,?,?,?)",
                (USER.principal, LIVE, 1, T, json.dumps(asdict(item), ensure_ascii=False)),
            )
        if deleted:
            db.execute(
                "INSERT INTO memory_items VALUES (?,?,?,?,NULL)", (USER.principal, DELETED, 4, T)
            )
        assert db.execute("PRAGMA user_version").fetchone() == (5,)
    assert not (path / "restore.head.memory.json").exists()
    return db_path


@pytest.mark.parametrize("live, deleted", [(True, False), (False, True), (True, True)])
async def test_first_open_v5_and_reopen(tmp_path: Path, live: bool, deleted: bool) -> None:
    db_path = original_v5(tmp_path, live=live, deleted=deleted)
    for _ in range(2):
        async with opened(tmp_path, seed=False) as chat:
            assert not chat.book.store.quarantined
            items = await page(endpoint(chat, tmp_path))
            assert [item["memory_id"] for item in items] == ([LIVE] if live else [])
            with closing(sqlite3.connect(db_path)) as db:
                assert db.execute("PRAGMA user_version").fetchone() == (6,)
                assert db.execute("PRAGMA foreign_key_check").fetchall() == []
                if deleted:
                    assert db.execute(
                        """SELECT m.body, d.revision, d.active, d.source_id, d.source_revision,
                              f.deleted, f.revision, f.changed_at
                           FROM memory_items m JOIN memory_dependencies d USING (principal, memory_id)
                           JOIN memory_revision_fences f USING (principal, memory_id)
                           WHERE m.memory_id=?""",
                        (DELETED,),
                    ).fetchone() == (None, 4, 0, None, None, 1, 4, T)
    assert len(list(tmp_path.glob("before-v6-*.sqlite3"))) == 1


async def test_interrupted_v6_recovers_only_a_proven_deletion(tmp_path: Path) -> None:
    db_path = original_v5(tmp_path)
    async with opened(tmp_path, seed=False):
        pass
    with closing(sqlite3.connect(db_path, autocommit=True)) as db:
        db.execute("DELETE FROM memory_dependencies WHERE memory_id=?", (DELETED,))
        db.execute("DELETE FROM memory_revision_fences WHERE memory_id=?", (DELETED,))
    async with opened(tmp_path, seed=False) as chat:
        assert not chat.book.store.quarantined
        assert len(await page(endpoint(chat, tmp_path))) == 1
    with closing(sqlite3.connect(db_path, autocommit=True)) as db:
        assert db.execute(
            "SELECT active FROM memory_dependencies WHERE memory_id=?", (DELETED,)
        ).fetchone() == (0,)
        db.execute("DELETE FROM memory_dependencies WHERE memory_id=?", (LIVE,))
    with pytest.raises(RuntimeError, match="incomplete_memory"):
        async with opened(tmp_path, seed=False):
            pytest.fail("a missing live dependency is not a proven deletion")


async def test_new_upgrade_backup_is_not_an_indefinite_copy(tmp_path: Path) -> None:
    original_v5(tmp_path)
    async with opened(tmp_path, seed=False) as chat:
        assert len(await page(endpoint(chat, tmp_path))) == 1
    (backup,) = tmp_path.glob("before-v6-*.sqlite3")
    with closing(sqlite3.connect(backup)) as db:
        assert db.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert db.execute("SELECT memory_id,revision,body FROM memory_items").fetchall() == [
            (DELETED, 4, None)
        ]
    assert "合成测试样本".encode() not in backup.read_bytes()
