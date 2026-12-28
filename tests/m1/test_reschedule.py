"""An edit is not evidence of delivery. Exercise the durable scheduler, not just candidates."""

from pathlib import Path
from unittest.mock import Mock

import pytest

from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.bootstrap import local_contract, open_book
from hestia_core.domain.reminder import Notice
from tests.m1.test_book import rows
from tests.m1.test_endpoint import call
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, WINDOW, T, action, alarm, edit

pytestmark = pytest.mark.asyncio
PLAIN = {"zone": "Asia/Shanghai", "due": T}


@pytest.mark.parametrize("visible", [False, True])
@pytest.mark.parametrize("multistage", [False, True])
async def test_exhausted_move_gets_one_new_cycle(
    tmp_path: Path, visible: bool, multistage: bool
) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    due = T + (5400 if multistage else 600)
    window = {**WINDOW, "due": due, "deadline": due + 5400} if multistage else {**PLAIN, "due": due}
    move = edit("reschedule", schedule=window)
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(schedule=WINDOW if multistage else PLAIN))
        await book.tick()
        if multistage:
            for delta in [3300, 1380]:
                clock.advance_wall(delta)
                await book.tick()
        assert len(sink) == (3 if multistage else 1)
        if visible:
            for notice in sink:
                assert await book.observe(notice.operation, "visible")
        assert (await rows(book))[0]["wake"] is None
        receipt = await book.handle(USER, move)
        assert (await rows(book))[0]["wake"] == due
        assert receipt["plan"] == "scheduled" and receipt["wake"] == due
        await book.handle(USER, edit("read", 2))
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        assert receipt == await book.handle(USER, move)
        clock.advance_wall(due - int(clock.now().timestamp()))
        await book.tick()
        await book.tick()
        assert sink[-1].submitted == due and sink[-1].revision == 3
        assert await book.handle(USER, move) == receipt
        await book.handle(USER, edit("ack", 3))
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.tick()
        if multistage:
            for delta in [3300, 1380]:
                clock.advance_wall(delta)
                await book.tick()
        assert len(sink) == (6 if multistage else 2)
        assert len({n.operation for n in sink}) == len({n.stage for n in sink}) == len(sink)
        assert (await rows(book))[0]["wake"] is None


async def test_changed_due_supersedes_snooze_but_deadline_only_keeps_it(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.tick()
        await book.handle(USER, edit("snooze", until=T + 4200))
        result = await book.handle(
            USER, edit("reschedule", 2, schedule={**WINDOW, "deadline": T + 2400})
        )
        assert result["plan"] == "expires_before_snooze" and result["wake"] is None
        assert (await rows(book))[0]["snooze"] == T + 4200
        result = await book.handle(USER, edit("reschedule", 3, schedule={**WINDOW, "due": T + 300}))
        assert result["wake"] == T + 300
        assert (await rows(book))[0]["snooze"] is None
        clock.advance_wall(300)
        await book.tick()
        clock.advance_wall(3000)
        await book.tick()
        assert [n.submitted for n in sink] == [T, T + 300, T + 3300]


async def test_global_hold_does_not_promise_or_consume_a_new_cycle(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    move = edit("reschedule", schedule={**PLAIN, "due": T + 60})
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(schedule=PLAIN))
        await book.tick()
        await book.handle(USER, action("hold", "h"))
        receipt = await book.handle(USER, move)
        assert receipt["plan"] == "held" and receipt["wake"] is None
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(60)
        await book.tick()
        assert len(sink) == 1 and (await rows(book))[0]["plan"] == "held"
        await book.handle(USER, action("release", "g"))
        assert await book.handle(USER, move) == receipt
        assert (await rows(book))[0]["plan"] == "scheduled"
        await book.tick()
        assert [n.submitted for n in sink] == [T, T + 60]
        assert await book.observe(sink[0].operation, "visible")
        notices = (await rows(book))[0]["notices"]
        assert {n["operation"]: n["result"] for n in notices} == {
            sink[0].operation: "visible",
            sink[1].operation: "unknown",
        }


async def test_reschedule_after_yield_cannot_reclaim_execution(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(schedule=PLAIN))
        await book.yield_to_phone(USER, "r", "phone", 1)
        result = await book.handle(USER, edit("reschedule", schedule={**PLAIN, "due": T + 90}))
        assert result["plan"] == "handoff_pending" and result["wake"] is None
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(90)
        await book.tick()
        item = (await rows(book))[0]
        assert item["handoff_pending"] and item["handoff_warning"] == "version_changed"
        assert not sink and item["handoff_owner"] == "none"


async def test_expired_rearmed_plain_has_no_catchup_and_can_move_again(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(schedule=PLAIN))
        await book.tick()
        await book.handle(USER, edit("reschedule", schedule={**PLAIN, "due": T + 300}))
        await book.handle(USER, edit("pause", 2))
        receipt = await book.handle(USER, edit("reschedule", 3, schedule={**PLAIN, "due": T + 400}))
        assert receipt["plan"] == "paused" and receipt["wake"] is None
        await book.handle(USER, edit("resume", 4))
        clock.advance_wall(460)
        await book.tick()
        assert len(sink) == 1 and (await rows(book))[0]["expired"]
        await book.handle(USER, edit("reschedule", 5, schedule={**PLAIN, "due": T + 600}))
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(140)
        await book.tick()
        assert [n.submitted for n in sink] == [T, T + 600]


@pytest.mark.parametrize("once, code", [(True, "once_used"), (False, "no_remaining_stage")])
async def test_ipc_rejects_empty_plan_not_success(tmp_path: Path, once: bool, code: str) -> None:
    mac = Mock(spec=Mac)
    mac.verify.return_value = True
    async with open_book(tmp_path, clock=FakeClock(), submit=mac.submit) as book:
        api = LocalEndpoint(book, mac, local_contract(), tmp_path / "stopped", "manual")
        await book.handle(USER, alarm(once=once, schedule=PLAIN))
        await book.tick()
        reply = await call(
            api,
            dict(
                kind="reschedule",
                request_id="move",
                target="r",
                revision=1,
                occurred_at=T,
                schedule={**PLAIN, "due": T + (100 if once else 0)},
            ),
        )
        assert reply == {"ok": False, "code": code}
        assert (await rows(book))[0]["revision"] == 1
        await book.tick()
        assert mac.submit.call_count == 1
