"""E-05: synthetic counterexamples for the measurement tool, NOT device evidence."""

from pathlib import Path
from typing import Any

import pytest

from scripts.b5 import assess, validate_attachments


def sample(count: int = 6) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    plan = [
        dict(
            instance=str(i),
            due=1000 + i,
            offline=i < 2,
            locked=True,
        )
        for i in range(count)
    ]
    observations = [
        dict(
            instance=str(i),
            time=1005 + i + (60 if i % 2 else 0),
            clock_offset=5,
            registered=True,
            permitted=True,
            offline=i < 2,
            locked=True,
            kind="visible",
            reference=f"synthetic-{i}",
        )
        for i in range(count)
    ]
    return plan, observations


def test_count_instances_not_attempts_and_correct_for_clock_skew() -> None:
    plan, rows = sample()
    result = assess(plan, rows)
    assert result["counts_met"] and result["in_window"] == 6 and result["offline_locked"] == 2
    assert not assess(*sample(5))["counts_met"]
    plan[0]["offline"] = False
    assert not assess(plan, rows)["counts_met"]
    with pytest.raises(ValueError, match="invalid_plan"):
        assess(plan + [plan[1]], rows)
    with pytest.raises(ValueError, match="missing_observation"):
        assess(plan, [rows[0] | dict(reference="")])


@pytest.mark.parametrize("field", ["locked", "offline", "permitted", "registered"])
def test_planned_conditions_are_not_evidence(field: str) -> None:
    plan, rows = sample()
    rows[0][field] = False
    result = assess(plan, rows)
    assert not result["counts_met"] and result["offline_locked"] == 1
    assert result["results"]["0"] == (
        "condition_mismatch" if field in ("locked", "offline") else "ineligible"
    )
    del rows[0][field]
    with pytest.raises(ValueError, match="missing_observation"):
        assess(plan, rows)


@pytest.mark.parametrize("kind", ["system", "read", "heard"])
def test_acceptance_or_opening_does_not_count_as_presentation(kind: str) -> None:
    plan, rows = sample(7)
    rows[-1]["kind"] = kind
    result = assess(plan, rows)
    assert result["planned"] == 7 and result["in_window"] == 6
    assert result["results"]["6"] == "unconfirmed" and result["counts_met"]


def test_failures_stay_in_denominator_even_after_six_successes() -> None:
    plan, rows = sample(12)
    rows[6]["registered"] = False
    rows[7]["permitted"] = False
    rows[8]["time"] -= 1
    rows[9]["time"] += 1
    rows[-1] = rows[10].copy()
    result = assess(plan, rows)
    assert result["planned"] == 12 and result["in_window"] == 6 and result["counts_met"]
    assert list(result["results"].values())[6:] == [
        "ineligible",
        "ineligible",
        "early",
        "late",
        "duplicate",
        "unconfirmed",
    ]


def test_visible_evidence_requires_existing_nonempty_attachment(tmp_path: Path) -> None:
    _, rows = sample(1)
    with pytest.raises(ValueError, match="missing_attachment"):
        validate_attachments(rows, tmp_path)

    attachment = tmp_path / "evidence" / "visible.png"
    attachment.parent.mkdir()
    attachment.write_bytes(b"screen evidence")
    rows[0]["reference"] = "evidence/visible.png"
    validate_attachments(rows, tmp_path)

    rows[0]["reference"] = "../outside.png"
    with pytest.raises(ValueError, match="missing_attachment"):
        validate_attachments(rows, tmp_path)

    rows[0]["reference"] = str(attachment)
    with pytest.raises(ValueError, match="invalid_attachment_reference"):
        validate_attachments(rows, tmp_path)

    attachment.write_bytes(b"")
    rows[0]["reference"] = "evidence/visible.png"
    with pytest.raises(ValueError, match="missing_attachment"):
        validate_attachments(rows, tmp_path)
