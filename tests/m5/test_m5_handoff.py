"""M5 A02 ownership transitions; no network or platform receipt is simulated here."""

import json
from pathlib import Path
from typing import Any, cast

import pytest

from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.application.ports import Ledger
from hestia_core.application.reminders import Book
from hestia_core.bootstrap import open_book
from hestia_core.domain.control import Message
from hestia_core.domain.handoff import Handoff
from hestia_core.domain.reminder import Notice
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, WINDOW, T, alarm, edit


async def rows(book: Book) -> list[dict[str, Any]]:
    return cast(list[dict[str, Any]], (await book.snapshot(USER))["tasks"])


def handoff_state(message: Message) -> dict[str, object]:
    return cast(dict[str, object], message["handoff"])


@pytest.mark.asyncio
async def test_yield_is_durable_and_mac_does_not_execute(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm())
        result = await book.yield_to_phone(USER, "r", "phone.install-1", 1)
        assert result["kind"] == "handoff_yielded"
        assignment = handoff_state(result)
        assert assignment["phase"] == "yielded"
        assert assignment["generation"] == 1
        assert assignment["control_version"] == 1
        assert assignment["valid_until"] == T + 4800
        repeated = await book.yield_to_phone(USER, "r", "phone.install-1", 1)
        assert handoff_state(repeated) == assignment
        with pytest.raises(ValueError, match="handoff_already_started"):
            await book.yield_to_phone(USER, "r", "phone.other", 1)
        await book.tick()
        assert notices == []
        row = (await rows(book))[0]
        assert row["handoff_owner"] == "none" and row["handoff_pending"]
        assert row["control_version"] == row["handoff"]["control_version"] == 1
        assert row["handoff"]["phase"] == "yielded"
        assert row["handoff"]["device_id"] == "phone.install-1"

    async with open_book(tmp_path, clock=clock, submit=notices.append) as reopened:
        await reopened.tick()
        row = (await rows(reopened))[0]
        assert row["handoff"]["phase"] == "yielded"
        assert row["handoff_owner"] == "none" and not notices


@pytest.mark.asyncio
async def test_yielded_task_does_not_block_other_mac_reminders(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm("r"))
        await book.handle(USER, alarm("r2"))
        await book.yield_to_phone(USER, "r", "phone.install-1", 1)
        await book.tick()
    assert [notice.target for notice in notices] == ["r2"]


@pytest.mark.asyncio
async def test_unknown_effect_prevents_yield(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm())
        await book.tick()
        with pytest.raises(ValueError, match="effect_unknown"):
            await book.yield_to_phone(USER, "r", "phone.install-1", 1)
        row = (await rows(book))[0]
        assert row["handoff_owner"] == "mac"
        assert row["handoff"]["phase"] == "mac_owned"


@pytest.mark.asyncio
async def test_consumed_one_time_alarm_cannot_be_yielded(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm(once=True))
        await book.tick()
        assert await book.observe(notices[0].operation, "system")
        with pytest.raises(ValueError, match="not_handoffable"):
            await book.yield_to_phone(USER, "r", "phone.install-1", 1)


def test_four_phase_transition_is_versioned_idempotent_and_fail_closed() -> None:
    initial = Handoff()
    yielded = initial.yield_to(
        "phone.install-1",
        task_revision=1,
        control_version=1,
        valid_until=T + 4800,
        now=T,
        has_unknown_effect=False,
    )
    assert yielded.owner == "none" and yielded.pending

    active = yielded.activate(
        device_id="phone.install-1",
        generation=1,
        task_revision=1,
        control_version=1,
        current_task_revision=1,
        current_control_version=1,
        now=T,
        registration_id="registration-1",
    )
    assert active.owner == "phone" and active.pending
    assert (
        active.activate(
            device_id="phone.install-1",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T,
            registration_id="registration-1",
        )
        == active
    )
    assert (
        active.activate(
            device_id="phone.install-1",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T + 4800,
            registration_id="registration-1",
        )
        == active
    )

    verified = active.verify(
        generation=1,
        registration_id="registration-1",
        current_task_revision=1,
        current_control_version=1,
        now=T,
    )
    assert verified.phase == "phone_verified" and verified.owner == "phone"
    assert (
        verified.verify(
            generation=1,
            registration_id="registration-1",
            current_task_revision=1,
            current_control_version=1,
            now=T,
        )
        == verified
    )
    assert (
        verified.verify(
            generation=1,
            registration_id="registration-1",
            current_task_revision=1,
            current_control_version=1,
            now=T + 4800,
        )
        == verified
    )

    with pytest.raises(ValueError, match="stale_handoff"):
        yielded.activate(
            device_id="phone.install-1",
            generation=0,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T,
            registration_id="registration-1",
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        yielded.activate(
            device_id="phone.install-1",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T + 4800,
            registration_id="registration-1",
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        yielded.activate(
            device_id="phone.install-1",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=2,
            current_control_version=2,
            now=T,
            registration_id="registration-1",
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        active.verify(
            generation=2,
            registration_id="registration-1",
            current_task_revision=1,
            current_control_version=1,
            now=T,
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        active.verify(
            generation=cast(Any, True),
            registration_id="registration-1",
            current_task_revision=1,
            current_control_version=1,
            now=T,
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        active.verify(
            generation=1,
            registration_id="registration-1",
            current_task_revision=2,
            current_control_version=2,
            now=T,
        )


def test_invalid_handoff_shape_and_unsupported_phase_transitions_are_rejected() -> None:
    with pytest.raises(ValueError, match="invalid_handoff_phase"):
        Handoff(phase=cast(Any, "unknown"))
    with pytest.raises(ValueError, match="invalid_handoff_version"):
        Handoff(control_version=0)
    with pytest.raises(ValueError, match="invalid_handoff_version"):
        Handoff(generation=True)
    with pytest.raises(ValueError, match="invalid_mac_handoff"):
        Handoff(device_id="phone.install-1")
    with pytest.raises(ValueError, match="invalid_handoff_device"):
        Handoff(phase="yielded", generation=1, device_id="bad device", valid_until=T + 1)
    with pytest.raises(ValueError, match="invalid_handoff_device"):
        Handoff(phase="yielded", generation=1, device_id=cast(Any, 7), valid_until=T + 1)
    with pytest.raises(ValueError, match="unexpected_registration"):
        Handoff(
            phase="yielded",
            generation=1,
            device_id="phone.install-1",
            valid_until=T + 1,
            registration_id="registration-1",
        )
    with pytest.raises(ValueError, match="missing_registration"):
        Handoff(
            phase="phone_active",
            generation=1,
            device_id="phone.install-1",
            valid_until=T + 1,
        )

    initial = Handoff()
    with pytest.raises(ValueError, match="stale_handoff_version"):
        initial.with_mac_versions(0, 1)
    with pytest.raises(ValueError, match="invalid_handoff_device"):
        initial.yield_to(
            "phone with space",
            task_revision=1,
            control_version=1,
            valid_until=T + 1,
            now=T,
            has_unknown_effect=False,
        )
    with pytest.raises(ValueError, match="invalid_handoff_window"):
        initial.yield_to(
            "phone.install-1",
            task_revision=1,
            control_version=1,
            valid_until=T,
            now=T,
            has_unknown_effect=False,
        )
    with pytest.raises(ValueError, match="effect_unknown"):
        initial.yield_to(
            "phone.install-1",
            task_revision=1,
            control_version=1,
            valid_until=T + 1,
            now=T,
            has_unknown_effect=True,
        )
    exhausted = Handoff(generation=2147483647)
    with pytest.raises(ValueError, match="handoff_generation_exhausted"):
        exhausted.yield_to(
            "phone.install-1",
            task_revision=1,
            control_version=1,
            valid_until=T + 1,
            now=T,
            has_unknown_effect=False,
        )

    yielded = initial.yield_to(
        "phone.install-1",
        task_revision=1,
        control_version=1,
        valid_until=T + 60,
        now=T,
        has_unknown_effect=False,
    )
    with pytest.raises(ValueError, match="invalid_registration"):
        yielded.activate(
            device_id="phone.install-1",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T,
            registration_id="bad registration",
        )
    with pytest.raises(ValueError, match="stale_handoff"):
        yielded.activate(
            device_id="phone.other",
            generation=1,
            task_revision=1,
            control_version=1,
            current_task_revision=1,
            current_control_version=1,
            now=T,
            registration_id="registration-1",
        )


@pytest.mark.asyncio
async def test_edit_after_yield_invalidates_old_activation_without_reclaiming(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    notices: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        await book.handle(USER, alarm())
        offer = await book.yield_to_phone(USER, "r", "phone.install-1", 1)
        await book.handle(USER, edit("reschedule", 1, schedule={**WINDOW, "due": T + 60}))
        row = (await rows(book))[0]
        assert row["revision"] == 2
        assert row["control_version"] == 2
        assert row["handoff"]["phase"] == "yielded"
        assert row["handoff_pending"]
        assert row["handoff"]["task_revision"] == offer["revision"]
        with pytest.raises(ValueError, match="stale_handoff"):
            Handoff(**row["handoff"]).activate(
                device_id="phone.install-1",
                generation=1,
                task_revision=1,
                control_version=1,
                current_task_revision=2,
                current_control_version=2,
                now=T,
                registration_id="registration-1",
            )
        await book.tick()
        assert notices == []


@pytest.mark.asyncio
async def test_mac_owned_edit_advances_task_and_control_versions(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        await book.handle(
            USER,
            edit(
                "reschedule",
                1,
                schedule={**WINDOW, "due": T + 60},
            ),
        )
        row = (await rows(book))[0]
        assert row["revision"] == 2 and row["control_version"] == 2
        assert row["handoff"]["task_revision"] == 2
        assert row["handoff"]["control_version"] == 2


@pytest.mark.asyncio
async def test_legacy_reminder_json_gets_matching_versions_before_yield(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        await book.handle(USER, alarm())
        await book.handle(
            USER,
            edit("reschedule", 1, schedule={**WINDOW, "due": T + 60}),
        )

        def remove_m5_fields(ledger: Ledger) -> None:
            db = cast(SqlLedger, ledger)._db
            row = db.execute(
                "SELECT body FROM reminders WHERE principal=? AND target=?",
                (USER.principal, "r"),
            ).fetchone()
            body = json.loads(row[0])
            body.pop("handoff")
            body.pop("control_version")
            db.execute(
                "UPDATE reminders SET body=? WHERE principal=? AND target=?",
                (json.dumps(body), USER.principal, "r"),
            )

        await book.store.transaction(remove_m5_fields)
        result = await book.yield_to_phone(USER, "r", "phone.install-1", 2)
        assignment = handoff_state(result)
        assert assignment["phase"] == "yielded"
        assert assignment["task_revision"] == 2
        assert assignment["control_version"] == 2
