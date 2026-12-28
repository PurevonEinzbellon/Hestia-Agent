"""E-04: a delayed initial permission callback must not consume a due stage."""

import asyncio
from pathlib import Path
from unittest.mock import Mock

import pytest

from hestia_core.adapters.mac import Mac
from hestia_core.bootstrap import open_book
from hestia_core.domain.reminder import Notice
from tests.m1.test_book import rows
from tests.support.fixtures import FakeClock
from tests.support.promises import CANCEL, USER, T, alarm

pytestmark = pytest.mark.asyncio


async def test_real_two_second_boundary_and_controls_with_synthetic_native_bridge(
    tmp_path: Path,
) -> None:
    mac = Mac.__new__(Mac)
    mac.notifications = True
    mac.lib = Mock()
    mac.lib.hestia_settings.return_value = -1
    clock = FakeClock()
    notices: list[Notice] = []
    delivered = asyncio.Event()
    loop = asyncio.get_running_loop()

    def submit(notice: Notice) -> None:
        notices.append(notice)
        loop.call_soon_threadsafe(delivered.set)

    async with open_book(tmp_path, clock=clock, submit=submit) as book:
        await book.handle(USER, alarm())
        await book.handle(USER, alarm("other"))
        task = asyncio.create_task(mac.schedule(book))
        try:
            async with asyncio.timeout(6):
                await asyncio.sleep(2.35)
                assert not notices and not task.done()
                assert all(row["rank"] == -1 for row in await rows(book))
                await book.handle(USER, CANCEL)
                clock.advance_wall(3)
                mac.lib.hestia_settings.return_value = 2
                await delivered.wait()
                assert [n.target for n in notices] == ["other"]
        finally:
            await book.drain(USER)
            await asyncio.wait_for(task, 2)


async def test_waiting_cannot_extend_window_or_override_a_new_stop(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm(schedule={"zone": "UTC", "due": T}))
        assert 0 < await book.tick(ready=lambda: False) <= 1
        clock.advance_wall(60)
        await book.tick(ready=lambda: False)
        assert (await rows(book))[0]["expired"]
        await book.tick(ready=lambda: True)
        assert not notices
