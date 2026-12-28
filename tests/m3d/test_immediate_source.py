"""Source fences apply to the live transaction, not just to restored profiles."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from hestia_core.application.ports import Ledger
from hestia_core.domain.control import Key
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import CAKE, FIX, endpoint, manage, page
from tests.m3b.test_retrieval import memory, memory_answer
from tests.support.b2 import opened, say

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("operation", ["correct", "delete"])
async def test_source_is_fenced_in_same_commit(tmp_path: Path, operation: str) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "other", "记住：我喜欢下棋"))
        await call(api, say(chat, "origin", "记住：" + CAKE))
        target, other = await page(api)
        sibling = replace(memory("a" * 32, CAKE), source_id="origin", fact_source="origin")

        def seed(ledger: Ledger) -> None:
            ledger.put_derived_memory(chat.owner, sibling, "origin", 1)
            ledger.put_memory("separate", sibling)

        await chat.book.store.transaction(seed)
        assert len(await page(api)) == 3
        if operation == "correct":
            result = await call(api, manage(target, "correct", "fix", text=FIX))
        else:
            review = await call(api, manage(target, "review"))
            result = await call(api, manage(target, "delete", "remove", claim=review["claim"]))
        assert result["ok"]
        notes = await page(api)
        assert [x["fact"] for x in notes] == (
            [FIX, other["fact"]] if operation == "correct" else [other["fact"]]
        )
        query = say(chat, "recall", "我上次说第一次独立做成了什么？")
        answer = memory_answer(await call(api, query))
        assert "蛋糕" not in str(answer)
        assert answer["status"] == ("supported" if operation == "correct" else "none")
        assert (
            await chat.book.store.transaction(
                lambda ledger: ledger.memory(Key("separate", sibling.memory_id))
            )
            == sibling
        )
        with closing(sqlite3.connect(tmp_path / "core.sqlite3")) as db:
            assert db.execute(
                """SELECT m.body, d.active, d.source_id, d.source_revision, d.revision, f.deleted
                   FROM memory_items m JOIN memory_dependencies d USING (principal, memory_id)
                   JOIN memory_revision_fences f USING (principal, memory_id)
                   WHERE principal=? AND memory_id=?""",
                (chat.owner, sibling.memory_id),
            ).fetchone() == (None, 0, None, None, 2, 1)
        with pytest.raises(ValueError, match="stale_revision"):
            await chat.book.store.transaction(
                lambda ledger: ledger.put_derived_memory(
                    chat.owner, replace(sibling, memory_id="b" * 32), "origin", 1
                )
            )
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert await page(api) == notes
        assert memory_answer(await call(api, query)) == answer


async def test_delete_review_binds_all_affected_revisions(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "origin", "记住：" + CAKE))
        (target,) = await page(api)
        review = await call(api, manage(target, "review"))
        sibling = replace(memory("a" * 32, CAKE), source_id="origin", fact_source="origin")
        await chat.book.store.transaction(
            lambda ledger: ledger.put_derived_memory(chat.owner, sibling, "origin", 1)
        )
        refused = await call(api, manage(target, "delete", "stale", claim=review["claim"]))
        assert refused == {"ok": False, "code": "review_required"}
        review = await call(api, manage(target, "review"))
        assert review["affected_count"] == 2
        item = (await page(api))[0]
        await call(api, manage(item, "disable", "stop", purpose="recall"))
        refused = await call(api, manage(target, "delete", "stale-again", claim=review["claim"]))
        assert refused == {"ok": False, "code": "review_required"}
        assert len(await page(api)) == 2


async def test_confirmation_is_not_withdrawal_of_an_unrelated_sibling(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "origin", CAKE))
        (original,) = await page(api)
        sibling = replace(memory("a" * 32, "我喜欢下棋"), source_id="origin", fact_source="origin")
        await chat.book.store.transaction(
            lambda ledger: ledger.put_derived_memory(chat.owner, sibling, "origin", 1)
        )
        assert (await call(api, say(chat, "confirm", "记住：" + CAKE)))["ok"]
        other, promoted = await page(api)
        assert (
            promoted["memory_id"] == original["memory_id"] and promoted["fact_source"] == "confirm"
        )
        assert other["memory_id"] == sibling.memory_id and other["fact_source"] == "origin"
    async with opened(tmp_path, seed=False) as chat:
        assert await page(endpoint(chat, tmp_path)) == [other, promoted]
