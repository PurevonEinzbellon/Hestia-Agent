"""Negative controls: rollback, damaged witness, authorization and stale review."""

import asyncio
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import cast

import pytest

from hestia_core.adapters.sqlite import checkpoint
from hestia_core.application.ports import Ledger
from hestia_core.domain.control import Key, Message
from tests.m1.test_book import rows
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import CAKE, FIX, endpoint, manage, page
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.fixtures import START, FakeClock, migration_files
from tests.support.promises import CANCEL, USER, alarm

pytestmark = pytest.mark.asyncio


async def test_v4_upgrade_no_backfill_or_transcript_backup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "core.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(checkpoint, "memory", lambda *args, **kwargs: None)
        async with opened(tmp_path, Fake(), seed=False) as chat:
            await chat.submit(USER, say(chat, "old", "sample-m3a-transcript"))
            await idle(chat)
            await chat.book.handle(USER, alarm())
    with monkeypatch.context() as patch:
        broken = tmp_path / "resources/migrations/005_memory.sql"
        broken.parent.mkdir(parents=True)
        broken.write_text("CREATE TABLE memory_items(id); PRAGMA user_version=5; BAD SQL;")
        patch.setattr(checkpoint, "files", migration_files(tmp_path))
        with pytest.raises(sqlite3.Error):
            async with opened(tmp_path, seed=False):
                pytest.fail()
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (4,)
        assert not db.execute("SELECT name FROM sqlite_schema WHERE name='memory_items'").fetchone()
    async with opened(tmp_path, seed=False) as chat:
        assert not await page(endpoint(chat, tmp_path))
        state = await view(chat)
        assert state["turns"][0]["text"] == "sample-m3a-transcript"
        assert len(state["usage"]) == len(await rows(chat.book)) == 1
        await chat.submit(USER, say(chat, "new", "记住" + CAKE))
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA user_version").fetchone() == (6,)
    backups = list(tmp_path.glob("before-v5-*.sqlite3"))
    assert len(backups) == 2
    for copy in backups:
        assert b"sample-m3a-transcript" not in copy.read_bytes()
        with closing(sqlite3.connect(copy)) as db:
            assert db.execute("SELECT count(*) FROM turns").fetchone() == (0,)
            assert db.execute("SELECT count(*) FROM model_attempts").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM reminders").fetchone() == (1,)
    path.write_bytes(backups[0].read_bytes())
    async with opened(tmp_path, seed=False) as chat:
        assert chat.book.store.quarantined
        with pytest.raises(ValueError, match="restore_isolated"):
            await chat.memory_view(USER, dict(kind="memory_list", offset=0))
        await chat.book.handle(USER, CANCEL)
    assert len(list(tmp_path.glob("before-v5-*.sqlite3"))) == 2


@pytest.mark.parametrize("damage", ["profile", "database", "missing"])
async def test_deleted_memory_never_reappears_after_partial_restore(
    tmp_path: Path, damage: str
) -> None:
    database = tmp_path / "core.sqlite3"
    head = tmp_path / "control.head"
    witness = tmp_path / "restore.head"
    async with opened(tmp_path, seed=False) as chat:
        await chat.book.handle(USER, alarm())
        data = say(chat, "a", "记住" + CAKE)
        await chat.submit(USER, data)
    old, before = database.read_bytes(), head.read_bytes()
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        (item,) = await page(api)
        review = await call(api, manage(item, "review"))
        assert (await call(api, manage(item, "delete", "d", claim=review["claim"])))["ok"]
    if damage == "missing":
        witness.unlink()
    else:
        database.write_bytes(old)
        if damage == "profile":
            head.write_bytes(before)
    for _ in range(2):
        async with opened(tmp_path, seed=False) as chat:
            assert chat.book.store.quarantined
            api = endpoint(chat, tmp_path)
            for cmd in (
                dict(kind="memory_list", offset=0),
                manage(item, "review"),
                manage(item, "correct", "edit", text=FIX),
                data,
            ):
                assert await call(api, cmd) == {"ok": False, "code": "restore_isolated"}
            await chat.book.handle(USER, CANCEL)


async def test_live_witness_loss_and_failed_commit_are_not_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(path: Path, value: str) -> None:
        raise OSError("synthetic")

    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        with monkeypatch.context() as patch:
            patch.setattr(checkpoint, "persist", fail)
            result = await call(api, say(chat, "a", "记住" + CAKE))
            assert result == {"ok": False, "code": "service_unavailable"}
        assert chat.book.store.quarantined
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert not await page(api) and not (await view(chat))["turns"]
        assert (await call(api, say(chat, "a", "记住" + CAKE)))["ok"]
        (tmp_path / "restore.head").unlink()
        assert (await call(api, dict(kind="memory_list", offset=0)))["code"] == "restore_isolated"


async def test_stale_workers_cannot_replace_tombstone(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "记住" + CAKE))
        (item,) = await page(api)
        owner = chat.owner
        old = await chat.book.store.transaction(
            lambda ledger: ledger.memory(Key(owner, item["memory_id"]))
        )
        assert old
        review = await call(api, manage(item, "review"))
        assert (await call(api, manage(item, "delete", "d", claim=review["claim"])))["ok"]

        def stale(ledger: Ledger) -> None:
            ledger.put_memory(owner, replace(old, revision=3))

        with pytest.raises(ValueError, match="stale_revision"):
            await chat.book.store.transaction(stale)
        assert not await page(api)
        await call(api, say(chat, "new", "记住" + CAKE))
        (fresh,) = await page(api)
        assert fresh["memory_id"] != old.memory_id and fresh["source_id"] == "new"


async def test_review_expiry_restart_and_active_control_only(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        data = say(chat, "a", "记住" + CAKE)
        for user in (
            replace(USER, principal="other"),
            replace(USER, can_control=False),
            replace(USER, expires_at=START),
        ):
            with pytest.raises(PermissionError):
                await chat.submit(user, data)
            with pytest.raises(PermissionError):
                await chat.memory_view(user, dict(kind="memory_list", offset=0))
        assert not await page(api)
        await call(api, data)
        (item,) = await page(api)
        review = await call(api, manage(item, "review"))
        cast(FakeClock, chat.book.clock).advance_wait(120)
        assert (await call(api, manage(item, "delete", "d", claim=review["claim"])))[
            "code"
        ] == "review_required"
        renewed = await call(api, manage(item, "review"))
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert (await call(api, manage(item, "delete", "d", claim=renewed["claim"])))[
            "code"
        ] == "review_required"
        assert await page(api) == [item]


async def test_strict_contract_and_no_secret_in_either_store(tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "记住" + CAKE))
        (item,) = await page(api)
        query: Message = dict(kind="memory_list", offset=0)
        invalid: list[Message] = [
            query | dict(offset=True),
            query | dict(principal="local-mac"),
            query | dict(grant="a" * 32),
            manage(item, "disable", "b", purpose="all"),
            manage(item, "review") | dict(scope="all"),
            manage(item, "delete", "d"),
            manage(item, "delete", "d", claim="0" * 32, scope="all"),
            manage(item, "correct", "c", text=FIX, grant="a" * 32),
            manage(item, "correct", "c", text=FIX) | dict(revision=True),
        ]
        for cmd in invalid:
            assert await call(api, cmd) == {"ok": False, "code": "invalid_command"}
        for secret in ["我的验证码是123456", "我的密码是一个合成例子", "我喜欢用 API Key 作为名字"]:
            for cmd in (say(chat, "s", "记住" + secret), manage(item, "correct", "s", text=secret)):
                assert (await call(api, cmd))["code"] == "credential_in_speech"
        for fact in (
            "我朋友喜欢吃甜点",
            "假如我做成了蛋糕",
            "我喜欢茶，但别记住",
            "我喜欢喝茶\n暂停交材料",
        ):
            assert (await call(api, manage(item, "correct", "s", text=fact)))[
                "code"
            ] == "invalid_memory"
        assert await page(api) == [item]
        assert len((await view(chat))["turns"]) == 1 and not (await view(chat))["usage"]


async def test_paged_records_not_truncated_by_transcript(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        for n in range(51):
            await chat.submit(USER, say(chat, str(n), f"记住我完成了第{n}个合成项目"))
        assert len((await view(chat))["turns"]) == 50
        pages = await asyncio.gather(*(page(api, i) for i in (0, 20, 40)))
        assert [len(p) for p in pages] == [20, 20, 11]
        assert [int(i["source_id"]) for p in pages for i in p] == list(reversed(range(51)))
