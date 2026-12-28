"""D-01 and D-06: independent contract replays, plus the real M1 scheduler."""

import csv
from collections import Counter
from pathlib import Path

import pytest

from hestia_core.bootstrap import open_book
from hestia_core.domain.reminder import Notice
from tests.m1.test_book import rows
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, T, alarm, edit

DOCS = Path(__file__).resolve().parents[2] / "docs"


def table(file: str) -> list[dict[str, str]]:
    with (DOCS / file).open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream, strict=True))


def follow_up(row: dict[str, str]) -> str:
    if row["progress"] in ("done", "stopped"):
        return "close"
    if row["kind"] != "deadline":
        return "no_policy"
    if row["window"] == "lost":
        return "expired"
    if row["progress"] == "waiting":
        return "verify"
    if row["progress"] == "snooze" or row["quiet"] == "1":
        return "hold"
    if row["window"] != "new_stage":
        return "same_stage"
    return "reconcile" if row["initial"] == "unknown" else "next_stage"


def after_review(row: dict[str, str], *, owns_stage: bool, can_verify: bool) -> tuple[str, str]:
    """Second decision after one local evidence lookup. Neither output replays an old action."""
    decision = follow_up(row)
    if decision == "reconcile":
        decision = "next_stage" if owns_stage else "owner_unknown"
    check = "none"
    if row["progress"] == "waiting" and row["kind"] == "deadline":
        check = "verify_original" if can_verify else "unknown"
    return decision, check


def test_all_720_rows_and_two_distinct_exit_axes() -> None:
    data = table("delivery/fixtures/19C-阶段跟进组合.csv")
    assert len({tuple(row.values())[:-1] for row in data}) == len(data) == 720
    decisions: Counter[str] = Counter()
    for row in data:
        decision = follow_up(row)
        assert decision == row["result"]
        decisions[decision] += 1
        if decision == "reconcile":
            assert after_review(row, owns_stage=True, can_verify=False) == ("next_stage", "none")
            assert after_review(row, owns_stage=False, can_verify=True) == ("owner_unknown", "none")
        if decision == "expired" and row["progress"] == "waiting":
            decisions["expired_but_pending"] += 1
            assert after_review(row, owns_stage=True, can_verify=True) == (
                "expired",
                "verify_original",
            )
            assert after_review(row, owns_stage=True, can_verify=False) == ("expired", "unknown")
    assert decisions == dict(
        close=288,
        no_policy=288,
        expired=48,
        hold=48,
        verify=32,
        same_stage=8,
        reconcile=4,
        next_stage=4,
        expired_but_pending=16,
    )


@pytest.mark.asyncio
async def test_old_unknown_does_not_consume_new_local_stages_across_restart(tmp_path: Path) -> None:
    clock = FakeClock()
    sink: list[Notice] = []
    async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm())
        await book.tick()
        clock.advance_wall(300)
        await book.handle(USER, edit("read"))
        await book.handle(USER, edit("ack", 2))
        await book.tick()
        assert len(sink) == 1
    for at, expected in [(3300, 2), (4200, 2), (4680, 3), (4800, 3), (5400, 3)]:
        clock.wall = clock.wall.fromtimestamp(T + at, clock.wall.tzinfo)
        async with open_book(tmp_path, clock=clock, submit=sink.append) as book:
            await book.tick()
            await book.tick()
            assert len(sink) == expected
            task = (await rows(book))[0]
            assert task["read"] and task["acknowledged"] and task["status"] == "active"
            assert all(item["result"] == "unknown" for item in task["notices"])
            assert task["elapsed"] == (at >= 4800)
    assert [n.stage for n in sink] == ["first", "margin", "last"]
    assert len({n.operation for n in sink}) == 3


def test_existing_unread_is_not_a_new_notification_or_completion() -> None:
    data = table("clients/fixtures/22D-阅读与跟进.csv")
    assert len(data) == 36
    for row in data:
        current = row["opened"] == "current"
        assert int(row["unread"]) == int(not current)
        feedback = row["feedback"]
        completed = feedback in ("verified", "reported")
        assert row["completion"] == (feedback if completed else "unverified")
        if completed:
            expected = "complete"
        elif feedback == "stop":
            expected = "stopped"
        elif row["actionable"] == "0":
            expected = "expired"
        elif feedback == "snooze":
            expected = "snoozed"
        else:
            expected = "await_stage"
        assert row["next_action"] == expected


def test_target_change_invalidates_each_diff_without_deleting_it_or_reopening_authority() -> None:
    data = table("clients/fixtures/22D-双端提交顺序.csv")
    assert len({(row["order"], row["variant"]) for row in data}) == len(data) == 60
    held = 0
    for row in data:
        current = 1
        accepted = False
        revision_for_diff = None
        log = []
        for event in row["order"].split():
            if event == "X":
                current += 1
                continue
            if event.islower():
                result = "receipt_only"
            elif accepted and row["variant"] == "same":
                result = "same_origin"
            elif current != 1:
                result = "stale_blocked"
            elif accepted:
                result = "diff_review"
                revision_for_diff = current
            else:
                result = "accepted"
                accepted = True
            log.append(f"{event}:{result}")
        assert ";".join(log) == row["outcomes"]
        assert accepted == bool(int(row["origin_accepts"]))
        assert (revision_for_diff is not None) == bool(int(row["diff_review"]))
        if revision_for_diff is not None:
            held += 1
            assert revision_for_diff != current
            # Replaying either original request can only retrieve a receipt.
            assert log.count("p:receipt_only") == log.count("m:receipt_only") == 1
    assert held == 16
