"""E-06: synthetic concurrent private IPC while provider response is withheld."""

import asyncio
from pathlib import Path

import pytest

from hestia_core.domain.control import Message
from hestia_core.domain.conversation import Response, Usage
from tests.m1.test_book import rows
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import USER, T, alarm


@pytest.mark.asyncio
async def test_controls_and_replays_survive_slow_response_and_meter_corrections(
    tmp_path: Path,
) -> None:
    model = Fake(Response("不可见的合成迟到结果", Usage(11, 3)))
    model.release.clear()
    controls: list[Message] = [
        dict(kind="stop", target=f"task-{n}", revision=1, request_id=f"stop-{n}", occurred_at=T)
        for n in range(24)
    ]
    async with opened(tmp_path, model, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await asyncio.gather(*(chat.book.handle(USER, alarm(f"task-{n}")) for n in range(24)))
        same = say(chat, "same", "说说陶艺")
        try:
            async with asyncio.timeout(10):
                # Each submission traverses its own socketpair, nonce and schema validation.
                replies = await asyncio.gather(*(call(api, same) for _ in range(24)))
                assert replies[0]["ok"] and all(reply == replies[0] for reply in replies)
                await model.sent.wait()
                assert len(model.prompts) == 1
                claim = (await view(chat))["turns"][0]["claim"]
                first = await asyncio.gather(*(call(api, c) for c in controls))
                assert all(item["ok"] for item in first)
                await chat.configure(USER, chat.epoch, "main", None)
                tasks = await rows(chat.book)
                assert len(tasks) == 24 and all(t["stopped"] and t["revision"] == 2 for t in tasks)
                assert not model.release.is_set()
        finally:
            model.release.set()
        await idle(chat)
        state = await view(chat)
        assert state["turns"][0]["status"] == "revoked" and "合成迟到结果" not in str(state)
        (meter,) = state["usage"]
        assert meter["usage"]["prompt"] == 11 and meter["outcome"] == "late"
        await asyncio.gather(
            *(
                chat.correct(claim, version, Usage(25, version), 100 + version, "TEST")
                for version in [2, 4, 3, 4] * 8
            )
        )
        with pytest.raises(ValueError, match="receipt_conflict"):
            await chat.correct(claim, 4, Usage(55, 4), 104, "TEST")
    async with opened(tmp_path, model, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        assert await asyncio.gather(*(call(api, c) for c in controls)) == first
        assert await call(api, same) == replies[0]
        await idle(chat)
        assert len(model.prompts) == 1
        await chat.book.tick()
        assert all(t["stopped"] and not t["notices"] for t in await rows(chat.book))
        (meter,) = (await view(chat))["usage"]
        assert meter["version"] == 4 and meter["micros"] == 104 and meter["usage"]["prompt"] == 25
