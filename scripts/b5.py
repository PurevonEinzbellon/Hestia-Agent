"""Count B5 presentation evidence against a predeclared test plan. Never sign a release."""

import argparse
import json
from pathlib import Path
from typing import Any


def assess(plan: list[dict[str, Any]], observations: list[dict[str, Any]]) -> dict[str, Any]:
    """One row per planned positive instance, including lost connections and missing results."""
    planned: dict[str, dict[str, Any]] = {}
    evidence: dict[str, list[dict[str, Any]]] = {}
    for case in plan:
        instance = case.get("instance")
        if (
            not isinstance(instance, str)
            or not instance.strip()
            or instance in planned
            or type(case.get("due")) is not int
            or any(type(case.get(name)) is not bool for name in ("offline", "locked"))
        ):
            raise ValueError("invalid_plan")
        planned[instance] = case
        evidence[instance] = []
    for row in observations:
        key = row.get("instance")
        if (
            not isinstance(key, str)
            or key not in planned
            or row.get("kind") not in ("system", "visible", "heard", "read")
        ):
            raise ValueError("unplanned_observation")
        if row["kind"] != "visible":
            continue
        if (
            type(row.get("time")) is not int
            or type(row.get("clock_offset")) is not int
            or any(
                type(row.get(name)) is not bool
                for name in ("registered", "permitted", "offline", "locked")
            )
            or not isinstance(row.get("reference"), str)
            or not row["reference"].strip()
        ):
            raise ValueError("missing_observation")
        evidence[key].append(row)

    results = {}
    locked_offline = 0
    for instance, case in planned.items():
        rows = evidence[instance]
        if len(rows) > 1:
            result = "duplicate"
        elif not rows:
            result = "unconfirmed"
        else:
            observed = rows[0]
            delay = observed["time"] - observed["clock_offset"] - case["due"]
            if not observed["registered"] or not observed["permitted"]:
                result = "ineligible"
            elif any(case[k] != observed[k] for k in ("locked", "offline")):
                result = "condition_mismatch"
            elif delay < 0:
                result = "early"
            elif delay > 60:
                result = "late"
            else:
                result = "in_window"
                locked_offline += int(observed["locked"] and observed["offline"])
        results[instance] = result
    good = list(results.values()).count("in_window")
    return dict(
        planned=len(plan),
        in_window=good,
        offline_locked=locked_offline,
        counts_met=good >= 6 and locked_offline >= 2,
        results=results,
    )


def validate_attachments(observations: list[dict[str, Any]], root: Path) -> None:
    """Require every visible observation to cite a nonempty local attachment."""
    base = root.resolve()
    for row in observations:
        if row.get("kind") != "visible":
            continue
        reference = row.get("reference")
        if not isinstance(reference, str) or not reference.strip():
            raise ValueError("missing_observation")
        candidate = Path(reference)
        if candidate.is_absolute():
            raise ValueError("invalid_attachment_reference")
        try:
            resolved = (base / candidate).resolve(strict=True)
            resolved.relative_to(base)
        except (OSError, ValueError) as error:
            raise ValueError("missing_attachment") from error
        if not resolved.is_file() or resolved.stat().st_size == 0:
            raise ValueError("missing_attachment")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observations", type=Path)
    args = parser.parse_args()
    plan = json.loads(args.plan.read_bytes())
    observations = json.loads(args.observations.read_bytes())
    validate_attachments(observations, args.observations.parent)
    result = assess(plan, observations)
    print(json.dumps(result, indent=2))
    if not result["counts_met"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
