"""Control ordering at real writer barriers, without timeout-based ordering guesses."""

import asyncio
import threading
from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import writer
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.bootstrap import open_core
from hestia_core.domain.control import Delivery, Key, Message
from tests.support.fixtures import ACTOR, CANCEL, CREATE, QUERY, FakeClock, FakeReceiver

pytestmark = pytest.mark.asyncio


async def test_cancelled_waiter_does_not_retract_committed_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    ready, release = threading.Event(), threading.Event()

    class WaitingControl(SqlLedger):
        def save_receipts(self, key: Key, receipts: tuple[Message, ...]) -> None:
            super().save_receipts(key, receipts)
            if key.request_id == "control-02":
                ready.set()
                assert release.wait(5)

    monkeypatch.setattr(writer, "SqlLedger", WaitingControl)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        await core.handle(ACTOR, CREATE)
        stop = asyncio.create_task(core.handle(ACTOR, CANCEL))
        try:
            assert await asyncio.to_thread(ready.wait, 5)
            stop.cancel()
            transfer = asyncio.create_task(core.handoff(ACTOR, "request-01", "intent-01"))
        finally:
            release.set()
        with pytest.raises(asyncio.CancelledError):
            await stop
        assert await transfer is None
        status = await core.handle(ACTOR, CANCEL)
        assert status.intents[0].state == "cancelled" and len(status.blocks) == 1
        assert receiver.received == []


async def test_stop_queued_during_local_handoff(tmp_path: Path) -> None:
    clock = FakeClock()
    ready, release = threading.Event(), threading.Event()

    class PausedReceiver(FakeReceiver):
        def accept(self, delivery: Delivery) -> None:
            ready.set()
            assert release.wait(5)
            super().accept(delivery)

    receiver = PausedReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        await core.handle(ACTOR, CREATE)
        transfer = asyncio.create_task(core.handoff(ACTOR, "request-01", "intent-01"))
        queued = asyncio.Event()

        async def stop() -> None:
            queued.set()
            await core.handle(ACTOR, CANCEL)

        try:
            assert await asyncio.to_thread(ready.wait, 5)
            cancellation = asyncio.create_task(stop())
            await asyncio.wait_for(queued.wait(), 5)
            assert not cancellation.done()
        finally:
            release.set()
        sent = await transfer
        await cancellation
        result = await core.handle(ACTOR, QUERY)
        assert sent and receiver.received == [sent]
        assert result.blocks and result.intents[0].delivery == sent
        assert await core.handoff(ACTOR, "request-01", "intent-01") is None
