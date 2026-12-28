"""F-03/04 and D-04: projections are not permission, and time is not a receipt."""

import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hestia_core.bootstrap import open_book
from hestia_core.domain.handoff import Handoff
from hestia_core.domain.reminder import Notice
from tests.m5.test_m5_handoff import rows
from tests.support.fixtures import EXAMPLES, FakeClock
from tests.support.promises import CANCEL, USER, WINDOW, T, action, alarm, edit

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("yielded,revision", [(True, 3), (False, 1), (False, 3)])
async def test_core_cannot_project_untrusted_handoff_versions(
    tmp_path: Path, yielded: bool, revision: int
) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        if yielded:
            await book.yield_to_phone(USER, "r", "phone", 1)
        await book.handle(USER, edit("read"))
    with closing(sqlite3.connect(tmp_path / "core.sqlite3", autocommit=True)) as db:
        db.execute(
            "UPDATE reminders SET body=json_set(body, '$.handoff.task_revision', ?)", (revision,)
        )
    with pytest.raises(RuntimeError, match="incomplete_handoff"):
        async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None):
            pytest.fail("inconsistent evidence cannot be used for dispatch")


async def test_quarantined_old_copy_cannot_yield_even_after_reopen(tmp_path: Path) -> None:
    db = tmp_path / "core.sqlite3"
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm())
    old = db.read_bytes()
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, CANCEL)
    db.write_bytes(old)
    for _ in range(2):
        async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
            assert book.store.quarantined
            with pytest.raises(ValueError, match="restore_isolated"):
                await book.yield_to_phone(USER, "r", "phone", 1)
            assert (await rows(book))[0]["handoff"]["phase"] == "mac_owned"
            await book.tick()
    assert not notices
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, edit("stop"))
        assert (await rows(book))[0]["stopped"]


async def test_too_late_to_yield_keeps_the_only_executor(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(schedule={"zone": "UTC", "due": T}))
        clock.advance_wall(20)
        with pytest.raises(ValueError, match="handoff_too_late"):
            await book.yield_to_phone(USER, "r", "phone", 1)
        assert (await rows(book))[0]["handoff_owner"] == "mac"
        await book.tick()
        assert len(sink) == 1


async def test_global_hold_and_empty_snooze_window_cannot_be_bypassed(tmp_path: Path) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        await book.handle(USER, action("hold", "pause-all"))
        with pytest.raises(ValueError, match="not_handoffable"):
            await book.yield_to_phone(USER, "r", "phone", 1)
        await book.handle(USER, action("release", "release-all"))
        await book.handle(USER, edit("snooze", until=T + 4200))
        await book.handle(USER, edit("reschedule", 2, schedule={**WINDOW, "deadline": T + 3000}))
        with pytest.raises(ValueError, match="not_handoffable"):
            await book.yield_to_phone(USER, "r", "phone", 3)
        assert (await rows(book))[0]["handoff_owner"] == "mac"


async def test_latest_yield_and_replay_never_extend_activation_window(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        await book.handle(USER, alarm(schedule={"zone": "UTC", "due": T}))
        clock.advance_wall(15)
        first = await book.yield_to_phone(USER, "r", "phone", 1)
        clock.advance_wall(14)
        assert await book.yield_to_phone(USER, "r", "phone", 1) == first
        assert (await rows(book))[0]["handoff_warning"] == "activation_due"
        await book.handle(USER, edit("stop"))
        assert (await rows(book))[0]["handoff_warning"] == "version_changed"
        assert (await rows(book))[0]["handoff_owner"] == "none"


async def test_old_held_evidence_is_not_a_new_registration(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        await book.yield_to_phone(USER, "r", "phone", 1)
        task = (await rows(book))[0]
        offer = Handoff(**task["handoff"])
        with pytest.raises(ValueError, match="invalid_activation_window"):
            replace(offer, activate_by=offer.valid_until)
        pending = activate(offer, T + 1)
        assert pending.warning(1, 1, T + 2) == "registration_unconfirmed"
        verified = pending.verify(
            generation=1,
            registration_id="one-registration",
            current_task_revision=1,
            current_control_version=1,
            now=T + 120,
        )
        assert verified.warning(1, 1, T + 130) is None
        assert verified.warning(2, 2, T + 130) == "version_changed"


def activate(offer: Handoff, now: int) -> Handoff:
    return offer.activate(
        device_id="phone",
        generation=1,
        task_revision=1,
        control_version=1,
        current_task_revision=1,
        current_control_version=1,
        now=now,
        registration_id="one-registration",
    )


async def test_unconfirmed_activation_warns_then_closes_without_reclaim(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.yield_to_phone(USER, "r", "phone", 1)
        task = (await rows(book))[0]
        assert task["handoff"]["activate_by"] == T + 30
        assert task["handoff_warning"] is None
        clock.advance_wall(20)
        assert (await rows(book))[0]["handoff_warning"] == "activation_due"
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        clock.advance_wall(10)
        task = (await rows(book))[0]
        assert task["handoff_warning"] == "activation_unconfirmed"
        offer = Handoff(**task["handoff"])
        with pytest.raises(ValueError, match="activation_too_late"):
            activate(offer, T + 30)
        with pytest.raises(ValueError, match="activation_too_late"):
            await book.yield_to_phone(USER, "r", "phone", 1)
        # Contrast: phone registered before the line but the return receipt was lost.
        active = activate(offer, T + 29)
        assert activate(active, T + 80) == active
        assert (
            active.verify(
                generation=1,
                registration_id="one-registration",
                current_task_revision=1,
                current_control_version=1,
                now=T + 120,
            ).phase
            == "phone_verified"
        )
        await book.tick()
        assert not sink and task["handoff_owner"] == "none"
        clock.advance_wall(4770)
        assert (await rows(book))[0]["handoff_warning"] == "handoff_expired"
        await book.tick()
        assert not sink


async def test_cross_language_handoff_fixture_comes_from_core(tmp_path: Path) -> None:
    collected: list[dict[str, Any]] = []
    fields = (
        "target",
        "title",
        "revision",
        "control_version",
        "handoff_owner",
        "handoff_pending",
        "handoff",
    )
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        for event in ("initial", "yield", "read", "stop"):
            if event == "yield":
                await book.yield_to_phone(USER, "r", "phone", 1)
            elif event != "initial":
                await book.handle(USER, edit(event, 1 if event == "read" else 2))
            row = (await rows(book))[0]
            collected.append({name: row[name] for name in fields})
    assert collected == json.loads((EXAMPLES / "handoff" / "timeline.json").read_bytes())


async def test_snooze_past_original_end_uses_actual_window(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        await book.handle(USER, alarm(schedule={"zone": "UTC", "due": T}))
        await book.handle(USER, edit("snooze", until=T + 1200))
        clock.advance_wall(70)
        await book.yield_to_phone(USER, "r", "phone", 2)
        handoff = Handoff(**(await rows(book))[0]["handoff"])
        assert handoff.valid_until == T + 1260
        assert handoff.activate_by == T + 1230
        # Older projections can be displayed but cannot create fresh registrations.
        old = replace(handoff, activate_by=None)
        with pytest.raises(ValueError, match="activation_too_late"):
            old.activate(
                device_id="phone",
                generation=1,
                task_revision=2,
                control_version=2,
                current_task_revision=2,
                current_control_version=2,
                now=T + 120,
                registration_id="legacy",
            )
