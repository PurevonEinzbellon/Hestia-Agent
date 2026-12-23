"""M3D: dependency revisioning, revocation fences and conservative recovery."""

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from hestia_core.application.ports import Ledger
from hestia_core.domain.memory import Memory
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, manage, page
from tests.support.b2 import opened, say
from tests.support.promises import T

pytestmark = pytest.mark.asyncio


async def test_current_dependency_moves_on_correction_and_is_revoked_on_delete(
    tmp_path: Path,
) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
        assert saved["reason"] == "experience"
        with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
            assert db.execute(
                "SELECT revision,source_id,source_revision,active FROM memory_dependencies WHERE memory_id=?",
                (saved["memory_id"],),
            ).fetchone() == (1, "source", 1, 1)

        correction = manage(saved, "correct", "corrected", text="我第一次独立做成了饼干")
        assert (await call(api, correction))["ok"]
        (current,) = await page(api)
        assert current["revision"] == 2 and current["fact_source"] == "corrected"
        assert current["fact"] == "我第一次独立做成了饼干"

        assert (await call(api, manage(current, "disable", "disable", purpose="recall")))["ok"]
        (current,) = await page(api)
        assert current["revision"] == 3
        with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
            assert db.execute(
                "SELECT revision,source_id,active FROM memory_dependencies WHERE memory_id=?",
                (current["memory_id"],),
            ).fetchone() == (3, "corrected", 1)
            assert db.execute(
                "SELECT source_id FROM memory_source_fences ORDER BY source_id"
            ).fetchall() == [("source",)]

        review = await call(api, manage(current, "review"))
        deleted = await call(api, manage(current, "delete", "delete", claim=review["claim"]))
        assert deleted["ok"]
        with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
            assert db.execute(
                "SELECT revision,body FROM memory_items WHERE memory_id=?", (current["memory_id"],)
            ).fetchone() == (4, None)
            assert db.execute(
                "SELECT revision,source_id,source_revision,active FROM memory_dependencies WHERE memory_id=?",
                (current["memory_id"],),
            ).fetchone() == (4, None, None, 0)
            assert db.execute(
                "SELECT source_id FROM memory_source_fences ORDER BY source_id"
            ).fetchall() == [("corrected",), ("source",)]

        stale = Memory(
            memory_id="d" * 32,
            revision=1,
            fact="第一次独立做成蛋糕",
            source_id="source",
            source_at=T,
            zone="Asia/Shanghai",
            recorded_at=T,
            fact_source="source",
            fact_at=T,
            fact_zone="Asia/Shanghai",
            changed_at=T,
            proactive_blocked=False,
            cloud_blocked=True,
            reason="experience",
        )

        def delayed(ledger: Ledger) -> None:
            ledger.put_derived_memory(chat.owner, stale, "source", 1)

        with pytest.raises(ValueError, match="stale_revision"):
            await chat.book.store.transaction(delayed)
        assert not await page(api)


async def test_v5_upgrade_backfills_only_live_current_dependencies(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
    with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
        db.execute("DROP TABLE memory_dependencies")
        db.execute("DROP TABLE memory_source_fences")
        db.execute("DROP TABLE memory_revision_fences")
        db.execute("DROP TABLE memory_capture_settings")
        db.execute("PRAGMA user_version=5")
        db.commit()
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert not chat.book.store.quarantined
        assert (await page(api))[0] == saved
        with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (6,)
            assert db.execute(
                "SELECT revision,source_id,source_revision,active FROM memory_dependencies WHERE memory_id=?",
                (saved["memory_id"],),
            ).fetchone() == (1, "source", 1, 1)
        backups = list(tmp_path.glob("before-v6-*.sqlite3"))
        assert len(backups) == 1
        with closing(sqlite3.connect(backups[0])) as db:
            assert db.execute("PRAGMA user_version").fetchone() == (5,)
            assert db.execute("SELECT count(*) FROM turns").fetchone() == (0,)


async def test_old_database_and_missing_restore_witness_remain_fail_closed(tmp_path: Path) -> None:
    database = tmp_path / "core.sqlite3"
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
    old = database.read_bytes()
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        review = await call(api, manage(saved, "review"))
        await call(api, manage(saved, "delete", "delete", claim=review["claim"]))

    database.write_bytes(old)
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert chat.book.store.quarantined
        assert await call(api, {"kind": "memory_list", "offset": 0}) == {
            "ok": False,
            "code": "restore_isolated",
        }
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(
            "SELECT revision,body FROM memory_items WHERE memory_id=?", (saved["memory_id"],)
        ).fetchone() == (2, None)
        assert db.execute(
            "SELECT revision,source_id,source_revision,active FROM memory_dependencies WHERE memory_id=?",
            (saved["memory_id"],),
        ).fetchone() == (2, None, None, 0)

    (tmp_path / "restore.head").unlink()
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined


async def test_manifest_ahead_of_heads_preserves_revocation_after_interrupted_commit(
    tmp_path: Path,
) -> None:
    database = tmp_path / "core.sqlite3"
    local_head = tmp_path / "control.head"
    witness = tmp_path / "restore.head"
    manifest = tmp_path / "restore.head.memory.json"
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
    old_database = database.read_bytes()
    old_local = local_head.read_bytes()
    old_witness = witness.read_bytes()

    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        review = await call(api, manage(saved, "review"))
        await call(api, manage(saved, "delete", "delete", claim=review["claim"]))
    ahead_manifest = manifest.read_bytes()

    # Model a crash after the external memory manifest is durable but before
    # either head or the SQLite transaction advances.
    database.write_bytes(old_database)
    local_head.write_bytes(old_local)
    witness.write_bytes(old_witness)
    manifest.write_bytes(ahead_manifest)
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert not chat.book.store.quarantined
        assert not await page(api)
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(
            "SELECT revision,body FROM memory_items WHERE memory_id=?", (saved["memory_id"],)
        ).fetchone() == (2, None)


@pytest.mark.parametrize("corruption", ["missing", "invalid_json", "unknown_schema"])
async def test_memory_manifest_corruption_is_fail_closed(tmp_path: Path, corruption: str) -> None:
    async with opened(tmp_path, seed=False):
        pass
    manifest = tmp_path / "restore.head.memory.json"
    if corruption == "missing":
        manifest.unlink()
    elif corruption == "invalid_json":
        manifest.write_text("{", encoding="utf-8")
    else:
        manifest.write_text('{"schema":2,"revisions":[],"sources":[]}', encoding="utf-8")
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined


async def test_source_fence_merge_tombstones_all_matching_dependencies(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
        sibling = Memory(
            memory_id="e" * 32,
            revision=1,
            fact="我第一次独立做成了蛋糕",
            source_id="source",
            source_at=T,
            zone="Asia/Shanghai",
            recorded_at=T,
            fact_source="source",
            fact_at=T,
            fact_zone="Asia/Shanghai",
            changed_at=T,
            proactive_blocked=False,
            cloud_blocked=True,
            reason="experience",
        )
        await chat.book.store.transaction(
            lambda ledger: ledger.put_derived_memory(chat.owner, sibling, "source", 1)
        )
        database = tmp_path / "core.sqlite3"
    old = database.read_bytes()
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        review = await call(api, manage(saved, "review"))
        await call(api, manage(saved, "delete", "delete", claim=review["claim"]))

    database.write_bytes(old)
    async with opened(tmp_path, seed=False):
        pass
    with closing(sqlite3.connect(database)) as db:
        assert db.execute(
            "SELECT revision,body FROM memory_items WHERE memory_id=?", (saved["memory_id"],)
        ).fetchone() == (2, None)
        assert db.execute(
            "SELECT revision,body FROM memory_items WHERE memory_id=?", (sibling.memory_id,)
        ).fetchone() == (2, None)
        assert db.execute(
            "SELECT revision,source_id,source_revision,active FROM memory_dependencies WHERE memory_id=?",
            (sibling.memory_id,),
        ).fetchone() == (2, None, None, 0)


async def test_incomplete_or_conflicting_dependency_ledger_fails_closed(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "我第一次独立做成了蛋糕"))
        (saved,) = await page(api)
    with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
        db.execute("DELETE FROM memory_dependencies WHERE memory_id=?", (saved["memory_id"],))
        db.commit()
    with pytest.raises(RuntimeError, match="incomplete_memory"):
        async with opened(tmp_path, seed=False):
            pytest.fail("missing dependency must not be treated as a valid memory")
