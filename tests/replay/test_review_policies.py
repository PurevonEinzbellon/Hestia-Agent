"""D-02, D-05, D-07 contract models only. No active preference, tool or billing adapter."""

import csv
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[2] / "docs"


@dataclass
class Adopted:
    kind: str
    state: str = "active"
    last_evidence: int = 0
    opposed: int | None = None

    def observe(self, day: int, signal: str) -> None:
        if self.state in ("revoked", "paused"):
            return
        if signal == "revoke":
            self.state = "revoked"
            return
        if self.kind == "explicit":
            return
        if self.kind == "preference" and signal == "fix":
            self.kind = "explicit"
            return
        if signal == "independent" and self.kind == "preference":
            self.last_evidence = day
            self.opposed = None
        if signal == "counter" and self.kind == "preference":
            if self.opposed is not None and self.opposed != day:
                self.state = "paused"
            self.opposed = day
        if self.kind == "pattern" and signal in ("positive_week", "reverse_week"):
            self.last_evidence = day
            if signal == "reverse_week":
                self.state = "paused" if self.opposed == day - 7 else "observe"
                self.opposed = day
            else:
                self.opposed = None  # A single better week cannot reactivate it.
        if day - self.last_evidence >= (28 if self.kind == "pattern" else 56):
            self.state = "paused"


@pytest.mark.parametrize("signal", ["silence", "reuse", "influenced"])
def test_sixty_days_without_independent_support(signal: str) -> None:
    explicit, inferred, pattern, fixed = (
        Adopted(k) for k in ("explicit", "preference", "pattern", "preference")
    )
    for day in range(1, 61):
        for rule in (explicit, inferred, pattern):
            rule.observe(day, signal)
        fixed.observe(day, "fix" if day == 49 else signal)
        assert explicit.state == fixed.state == "active"
        assert inferred.state == ("active" if day < 56 else "paused")
        assert pattern.state == ("active" if day < 28 else "paused")
    for rule in (explicit, fixed):
        rule.observe(61, "revoke")
        rule.observe(62, "reuse")
        assert rule.state == "revoked"
    inferred.observe(61, "independent")
    assert inferred.state == "paused"


def test_distinct_days_and_comparable_weeks_not_duplicate_votes() -> None:
    rule = Adopted("preference")
    rule.observe(8, "counter")
    rule.observe(8, "counter")
    assert rule.state == "active"
    rule.observe(11, "independent")
    rule.observe(12, "counter")
    assert rule.state == "active"
    rule.observe(13, "counter")
    assert rule.state == "paused"
    pattern = Adopted("pattern")
    for day, signal in [
        (7, "reverse_week"),
        (14, "influenced"),
        (21, "reverse_week"),
        (28, "positive_week"),
        (35, "reverse_week"),
    ]:
        pattern.observe(day, signal)
        assert pattern.state == "observe"
    pattern.observe(42, "reverse_week")
    assert pattern.state == "paused"


def test_eight_fridays_do_not_compound_the_systems_own_words() -> None:
    with (DOCS / "persona/fixtures/11-习惯证据对照.csv").open() as stream:
        samples = {row["example"]: row for row in csv.DictReader(stream)}
    for name in ("spaced", "self_loop", "echo_only", "expiry"):
        row = samples[name]
        weeks = row["weeks"].split()[-8:]
        supports = [i for i, week in enumerate(weeks) if week in ("S", "C")]
        assert len(supports) == int(row["support"])
        eligible = len(supports) >= 3 and weeks.count("S") >= 2 and supports[-1] - supports[0] >= 2
        assert eligible == bool(int(row["reuse"]))
    assert samples["expiry"]["reuse"] == "0"


MATCH = """grant_v=current_grant AND task_v=current_task
           AND target_v=current_target AND catalog_v=current_catalog"""


def test_ready_is_not_eligible_even_after_page_turn_or_repeated_scan() -> None:
    with (DOCS / "tools/fixtures/15-调用与回执.csv").open() as stream:
        invalid = [row for row in csv.DictReader(stream) if row["expected_phase"] == "ready"]
    changed = {
        "revoke": "current_grant",
        "edit": "current_task",
        "conflict": "current_target",
        "rebind": "current_catalog",
    }
    assert len(invalid) == 4
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("""CREATE TABLE jobs(id TEXT PRIMARY KEY, phase TEXT DEFAULT 'ready',
                    grant_v INT DEFAULT 1, current_grant INT DEFAULT 1,
                    task_v INT DEFAULT 1, current_task INT DEFAULT 1,
                    target_v INT DEFAULT 1, current_target INT DEFAULT 1,
                    catalog_v INT DEFAULT 1,current_catalog INT DEFAULT 1)""")
        for row in invalid:
            assert row["expected_sends"] == "0"
            event = row["events"].split()[0]
            db.execute(f"INSERT INTO jobs(id,{changed[event]}) VALUES (?,2)", (row["case"],))
        db.executemany("INSERT INTO jobs(id) VALUES (?)", [("changed_after_scan",), ("valid",)])
        scan = f"SELECT id FROM jobs WHERE phase='ready' AND {MATCH} ORDER BY rowid LIMIT 1"
        claim = f"UPDATE jobs SET phase='claimed' WHERE id=? AND phase='ready' AND {MATCH}"
        assert db.execute(scan).fetchone() == ("changed_after_scan",)
        db.execute("UPDATE jobs SET current_target=2 WHERE id='changed_after_scan'")
        assert db.execute(claim, ("changed_after_scan",)).rowcount == 0
        assert db.execute(scan).fetchone() == ("valid",)
        assert db.execute(claim, ("valid",)).rowcount == 1
        for _ in range(10):
            assert db.execute(scan).fetchone() is None
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE phase='ready'").fetchone() == (5,)


@dataclass(frozen=True)
class Settlement:
    attempt: str
    event: str
    period: str
    amount: int
    basis: str
    supersedes: str | None = None


def post(events: dict[str, Settlement], row: Settlement) -> int:
    """Atomic replacement of a cumulative synthetic amount, never an additive charge."""
    if (
        row.attempt != "A"
        or row.period != "original"
        or type(row.amount) is not int
        or row.amount < 0
    ):
        raise ValueError("unmatched")
    if row.basis not in ("itemized_invoice", "provider_receipt", "proved_not_sent"):
        raise ValueError("no_proof")
    if row.basis == "proved_not_sent" and row.amount != 0:
        raise ValueError("inconsistent")
    if row.event in events:
        if events[row.event] != row:
            raise ValueError("conflict")
    else:
        if row.supersedes != next(reversed(events), None):
            raise ValueError("unlinked_correction")
        events[row.event] = row
    return next(reversed(events.values())).amount


def test_bill_corrections_require_evidence_and_never_clear_on_timeout() -> None:
    events: dict[str, Settlement] = {}
    budget = 10 - 3
    reserved = 4
    for basis in ("timeout", "user_guess", "cancelled", "aggregate_only"):
        with pytest.raises(ValueError, match="no_proof"):
            post(events, Settlement("A", "missing", "original", 0, basis))
        assert not events and budget - reserved < 4
    first = Settlement("A", "invoice", "original", 2, "itemized_invoice")
    assert budget - post(events, first) == 5
    assert budget - post(events, first) == 5
    for invalid in (
        Settlement("B", "other", "original", 0, "provider_receipt"),
        Settlement("A", "other", "new", 0, "provider_receipt"),
        Settlement("A", "invoice", "original", 3, "itemized_invoice"),
        Settlement("A", "credit", "original", 0, "provider_receipt"),
    ):
        with pytest.raises(ValueError):
            post(events, invalid)
        assert list(events.values()) == [first]
    correction = Settlement("A", "bill-v2", "original", 3, "provider_receipt", "invoice")
    assert budget - post(events, correction) == 4
    assert budget - post(events, first) == 4  # original receipt replayed after its correction
    assert len(events) == 2
    assert (
        post({}, Settlement("A", "cancelled-before-submit", "original", 0, "proved_not_sent")) == 0
    )
