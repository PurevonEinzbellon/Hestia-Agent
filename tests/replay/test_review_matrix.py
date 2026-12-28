"""Cross-check X2 / X4 / X5. Only the Mac scheduler and Core ledger are live here."""

from collections import Counter
from dataclasses import replace
from functools import partial
from itertools import product
from pathlib import Path

import pytest

from hestia_core.application.ports import Ledger
from hestia_core.bootstrap import open_book
from hestia_core.domain.control import Key
from hestia_core.domain.reminder import Notice
from tests.replay.test_delivery_review import table
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, T, alarm


def register_for_test(ledger: Ledger, verified: bool) -> None:
    # No production phone adapter exists. Inject only successfully matched
    # domain evidence in a test transaction, never through an IPC write.
    task = ledger.reminder(Key(USER.principal, "r"))
    assert task is not None
    active = task.handoff.activate(
        device_id="test-phone",
        generation=1,
        task_revision=1,
        control_version=1,
        current_task_revision=task.revision,
        current_control_version=task.control_version,
        now=T,
        registration_id="test-registration",
    )
    if verified:
        active = active.verify(
            generation=1,
            registration_id="test-registration",
            current_task_revision=task.revision,
            current_control_version=task.control_version,
            now=T,
        )
    ledger.put(USER.principal, replace(task, handoff=active))


@pytest.mark.asyncio
async def test_x2_mac_scheduler_after_restart_and_synthetic_phone(tmp_path: Path) -> None:
    observed = []
    waiting: Counter[int] = Counter()
    committed: Counter[int] = Counter()
    for phase, mac, phone in product(range(4), range(2), range(2)):
        folder = tmp_path / f"{phase}-{mac}-{phone}"
        clock = FakeClock()
        notices: list[Notice] = []
        async with open_book(folder, clock=clock, submit=notices.append) as book:
            await book.handle(USER, alarm())
            if phase:
                await book.yield_to_phone(USER, "r", "test-phone", 1)
            if phase >= 2:
                await book.store.transaction(partial(register_for_test, verified=phase == 3))
        async with open_book(folder, clock=clock, submit=notices.append) as book:
            assert not book.store.quarantined
            record = await book.store.transaction(
                lambda ledger: ledger.reminder(Key(USER.principal, "r"))
            )
            assert record is not None
            assert record.handoff_pending == (phase in (1, 2))
            assert record.handoff.owner == ("mac", "none", "phone", "phone")[phase]
            for _ in range(2):
                await book.tick(ready=partial(bool, mac))
            assert len(notices) == int(mac and record.handoff.owner == "mac")
            handset = int(phone and record.handoff.owner == "phone")
            old = handset + int(mac and record.handoff.phase != "phone_verified")
            actual = handset + len(notices)
            waiting[old] += 1
            committed[actual] += 1
            observed.append([phase, mac, phone, old, actual])
    expected = table("review/X2-owner.csv")
    assert observed == [list(map(int, row.values())) for row in expected]
    assert waiting == {0: 7, 1: 8, 2: 1} and committed == {0: 10, 1: 6}
    print("X2 16/16; dual 1 -> 0; neither 7 -> 10; simulated phone, no presentation evidence")


def test_x4_unsubmitted_draft_and_copies_do_not_grant_another_use() -> None:
    grants = {"valid": {"local", "approved_cloud"}, "cloud_revoked": {"local"}, "deleted": set()}
    observed = []
    for submitted, source, requested, copies in product(
        (0, 1), grants, ("local", "approved_cloud", "other_cloud"), (1, 3)
    ):
        allowed = grants[source] if submitted else set()
        events = [("one-origin", "report_time")] * copies if "local" in allowed else []
        observed.append(
            [
                str(submitted),
                source,
                requested,
                str(copies),
                str(int(requested in allowed)),
                str(len(set(events))),
            ]
        )
    assert observed == [list(row.values()) for row in table("review/X4-use.csv")]
    assert len(observed) == 36 and sum(int(row[4]) for row in observed) == 6
    print("X4 36/36; 6 eligible uses; contract only")


def tally(choices: list[tuple[int, str]]) -> tuple[str, str]:
    # The 02A scenario is within one 28-day window, starting on Monday.
    support = [day for day, tag in choices if tag == "S"]
    votes = [tag for _, tag in choices if tag in ("S", "O")]
    unknown = sum(tag == "U" for _, tag in choices)
    eligible = (
        len(votes) >= 6
        and len(support) >= 5
        and len(support) / len(votes) >= 0.8
        and max(support) - min(support) >= 14
        and len({(day - 1) // 7 for day in support}) >= 3
        and len(votes) >= unknown
        and votes[-2:] != ["O", "O"]
    )
    return f"{len(support)}/{votes.count('O')}/{unknown}", str(int(eligible))


def test_x5_first_eligible_day_requires_distinct_original_choices() -> None:
    # Day 5 is the same action on Mac and phone. Day 4 is an exception and
    # Day 6 is outside the workday scope. Neither counts as opposition.
    choices: list[tuple[int, str]] = []
    observed = []
    for day, tag in zip([1, 3, 4, 5, 6, 8, 10, 12, 15, 17], "SUXSXSOUSS", strict=True):
        choices.extend([(day, tag)] * (2 if day == 5 else 1))
        unique = list(dict(choices).items())
        observed.append([str(day), tag, *tally(choices), *tally(unique)])
    assert observed == [list(row.values()) for row in table("review/X5-learning.csv")]
    assert [row[0] for row in observed if row[3] == "1"] == ["15", "17"]
    assert [row[0] for row in observed if row[5] == "1"] == ["17"]
    assert tally(unique[:-1] + [(17, "O")]) == ("4/2/2", "0")
    assert tally(unique + [(day, "U") for day in (18, 19, 22, 23, 24)]) == ("5/1/7", "0")
    print("X5 10/10; first eligible day 15 -> 17 after deduplication; contract only")
