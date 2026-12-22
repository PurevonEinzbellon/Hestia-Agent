import asyncio
import json
import time
from dataclasses import replace
from itertools import permutations
from pathlib import Path
from typing import Any, cast

import pytest

from hestia_core.application.core import RequestConflict
from hestia_core.application.reminders import Book
from hestia_core.bootstrap import local_contract, open_book
from hestia_core.domain.reminder import Notice
from tests.replay.test_x1 import Observation, judge
from tests.support.fixtures import FakeClock
from tests.support.promises import CANCEL, USER, WINDOW, T, action, alarm, edit

pytestmark = pytest.mark.asyncio


async def rows(book: Book) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], (await book.snapshot(USER))["tasks"])


async def test_product_x1(tmp_path: Path) -> None:
    results: dict[str, Observation] = {}
    for parts in permutations("NDXSB"):
        order = "".join(parts)
        if order.index("N") > min(order.index("S"), order.index("D")):
            continue
        events = iter(order)
        sink: list[Notice] = []
        for _ in range(2):
            async with open_book(tmp_path / order, clock=FakeClock(), submit=sink.append) as book:
                for step in events:
                    if step == "B":
                        break
                    if step == "N":
                        receipt = await book.handle(USER, alarm())
                    elif step == "D":
                        assert receipt == await book.handle(USER, alarm())
                    elif step == "X":
                        await book.handle(USER, CANCEL)
                    elif step == "S":
                        await book.tick()
                else:
                    tasks = await rows(book)
                    assert not tasks or tasks[0]["status"] == "cancelled"
                    if sink:
                        assert tasks[0]["notices"][0]["result"] == "unknown"
                    state = "submitted" if sink else ("cancelled" if tasks else "blocked")
                    results[order] = Observation(
                        state, len(sink), len(sink) if order.index("X") < order.index("S") else 0
                    )
                    break
    assert not judge(results)
    print("B1 X1 40/40 product storage + scheduler")


@pytest.mark.parametrize("kind", ["complete", "stop", "cancel"])
async def test_control_and_late_ack(tmp_path: Path, kind: str) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.tick()
        await book.handle(USER, CANCEL if kind == "cancel" else edit(kind))
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        op = sink[0].operation
        assert not await book.observe("not-the-operation", "system")
        assert await book.observe(op, "system")
        assert await book.observe(op, "visible")
        assert not await book.observe(op, "system")
        clock.advance_wall(3300)
        await book.tick()
        task = (await rows(book))[0]
        assert (
            task["status"]
            == {"complete": "reported_done", "stop": "active", "cancel": "cancelled"}[kind]
        )
        assert task["stopped"] == (kind == "stop")
        assert task["notices"][0]["result"] == "visible" and not task["read"]
        assert len(sink) == 1


@pytest.mark.parametrize("once", [True, False])
async def test_knowledge_is_not_completion_or_authority(tmp_path: Path, once: bool) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(once=once))
        await book.tick()
        await book.handle(USER, edit("read"))
        await book.handle(USER, edit("ack", 2))
        with pytest.raises(ValueError, match="stale_revision"):
            await book.handle(USER, edit("reschedule", schedule=WINDOW))
        if once:
            with pytest.raises(ValueError, match="once_used"):
                await book.handle(USER, edit("snooze", 3, until=T + 200))
        for at in (1, 3299, 3300, 3300, 3200, 4680, 5000):
            clock.advance_wall(T + at - clock.now().timestamp())
            await book.tick()
        assert [n.stage for n in sink] == (["first"] if once else ["first", "margin", "last"])
        row = (await rows(book))[0]
        assert row["read"] and row["acknowledged"] and row["status"] == "active"


@pytest.mark.parametrize("change", ["shorten", "extend", "resume", "complete", "later"])
async def test_snooze_rechecks_latest_window(tmp_path: Path, change: str) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.tick()
        await book.handle(USER, edit("snooze", until=T + 4200))
        if change in ("shorten", "extend"):
            deadline = T + (4000 if change == "shorten" else 9000)
            await book.handle(
                USER, edit("reschedule", 2, schedule=WINDOW | dict(deadline=deadline))
            )
        elif change != "later":
            await book.handle(USER, edit(change, 2))
        clock.advance_wall(3300)
        await book.tick()
        assert len(sink) == (2 if change == "resume" else 1)
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(900)
        await book.tick()
        await book.tick()
        assert len(sink) == (1 if change in ("shorten", "complete") else 2)
        if change in ("later", "extend"):
            assert sink[1].stage.startswith("later:")
        assert (await rows(book))[0]["expired"] == (change == "shorten")


async def test_simultaneous_resume_and_no_catchup(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        for i in range(8):
            await book.handle(USER, alarm(str(i)))
        await book.handle(USER, alarm("past", schedule=dict(zone="UTC", due=T)))
        await book.handle(USER, action("hold", "h"))
        await book.tick()
        assert not sink
    clock.advance_wall(4740)
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        assert (await book.snapshot(USER))["held"]
        await book.handle(USER, action("release", "g"))
        await asyncio.gather(*(book.tick() for _ in range(24)))
        assert len({n.operation for n in sink}) == len(sink) == 8
        assert {n.stage for n in sink} == {"last"}
        assert (await rows(book))[0]["expired"]


async def test_anchor_and_rollback(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(86399)
        await book.handle(USER, alarm(schedule=dict(zone="Asia/Shanghai", after=86400)))
        assert await book.tick() == 1
        clock.advance_wall(1)
        await book.tick()
        clock.advance_wall(-86400)
        await book.tick()
        assert len(sink) == 1
        assert (await rows(book))[0]["schedule"]["anchor"] == T


async def test_identity_precedence_and_memo(tmp_path: Path) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda n: pytest.fail()) as book:
        for user in (
            replace(USER, principal="other"),
            replace(USER, expires_at=FakeClock().now()),
            replace(USER, can_control=False),
        ):
            with pytest.raises(PermissionError):
                await book.handle(user, CANCEL)
        await book.handle(USER, action("memo", title="Example"))
        with pytest.raises(RequestConflict):
            await book.handle(USER, alarm())
        with pytest.raises(ValueError, match="no_active_alarm"):
            await book.handle(USER, edit("snooze", until=T + 1))
        await book.tick()
        await book.handle(USER, edit("complete"))
        assert (await rows(book))[0]["status"] == "reported_done"


async def test_bounded_worker_backpressure(tmp_path: Path) -> None:
    clock = FakeClock()
    received = asyncio.Event()
    release = asyncio.Event()
    loop = asyncio.get_running_loop()

    def post(n: Notice) -> None:
        loop.call_soon_threadsafe(received.set)

    async def slow_worker() -> None:
        await received.wait()
        await release.wait()

    async with open_book(tmp_path, clock=clock, submit=post) as book:
        for i in range(20):
            await book.handle(USER, alarm(str(i), schedule=dict(zone="UTC", after=300)))
        await book.handle(USER, alarm())
        worker = asyncio.create_task(slow_worker())
        runner = asyncio.create_task(book.run())
        try:
            async with asyncio.timeout(5):
                await received.wait()
                latencies = []
                for i in range(20):
                    start = time.perf_counter_ns()
                    ack = await book.handle(USER, action("cancel", f"c{i}", target=str(i)))
                    latencies.append(round((time.perf_counter_ns() - start) / 1e6, 3))
                    assert ack["control_status"] == "block_recorded" and not worker.done()
                assert sum(t["status"] == "cancelled" for t in await rows(book)) == 20
                print("B1 control ms:", latencies)
        finally:
            release.set()
            await book.drain(USER)
            await asyncio.gather(worker, runner)


async def test_contract_rejections() -> None:
    data = dict(
        kind="alarm",
        protocol_version=1,
        request_id="r",
        title="Test",
        occurred_at=T,
        schedule=WINDOW,
        once=False,
    )
    for diff in (
        dict(kind="send"),
        dict(kind="memo"),
        dict(kind="read"),
        dict(once=1),
        dict(title=" "),
        dict(owner="spoof"),
        dict(protocol_version=2),
        dict(schedule=WINDOW | dict(zone="Bad/Zone")),
        dict(schedule=WINDOW | dict(after=1)),
        dict(schedule=WINDOW | dict(deadline=T)),
    ):
        with pytest.raises(ValueError):
            local_contract().action(json.dumps(data | diff).encode())
    with pytest.raises(ValueError, match="duplicate_key"):
        local_contract().action(b'{"kind":"stop","kind":"cancel"}')


async def test_snoozed_plain_alarm_uses_new_window(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(once=True, schedule=dict(zone="UTC", after=60)))
        with pytest.raises(ValueError, match="outside_window"):
            await book.handle(USER, edit("snooze", until=T + 30))
        await book.handle(USER, edit("snooze", until=T + 1800))
        clock.advance_wall(1500)
        assert await book.tick() > 0 and not sink
        clock.advance_wall(300)
        await book.tick()
        assert len(sink) == 1


async def test_expired_during_commit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from hestia_core.adapters.sqlite import checkpoint

    clock = FakeClock()
    sink: list[Notice] = []
    original = checkpoint.persist

    def interrupt(path: Path, value: str) -> None:
        original(path, value)
        clock.advance_wall(60)

    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(once=True, schedule=dict(zone="UTC", due=T)))
        monkeypatch.setattr(checkpoint, "persist", interrupt)
        await book.tick()
        assert not sink
        assert (await rows(book))[0]["notices"][0]["result"] == "expired"


async def test_lost_handoff_does_not_break_next_task(tmp_path: Path) -> None:
    seen: list[str] = []

    def submit(n: Notice) -> None:
        seen.append(n.target)
        if len(seen) == 1:
            raise TimeoutError

    async with open_book(tmp_path, clock=FakeClock(), submit=submit) as book:
        for k in ("a", "b"):
            await book.handle(USER, alarm(k))
        for _ in range(3):
            await book.tick()
        assert sorted(seen) == ["a", "b"]
        assert all(r["notices"][0]["result"] == "unknown" for r in await rows(book))


async def test_moved_alarm_supersedes_old_wake(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.handle(USER, edit("reschedule", schedule=WINDOW | dict(due=T + 60)))
        await book.tick()
        assert not sink
        clock.advance_wall(60)
        await book.tick()
        await book.handle(USER, edit("reschedule", 2, schedule=WINDOW | dict(deadline=T + 9000)))
        await book.tick()
        assert len(sink) == 1 and sink[0].revision == 2
        assert (await rows(book))[0]["wake"] == T + 6900
