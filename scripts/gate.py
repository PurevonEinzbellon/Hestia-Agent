"""Require every planned job; only the platform's needs results are considered."""

import json
import os
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def evaluate(needs: object) -> dict[str, str]:
    plan = tomllib.loads((ROOT / "tools/checks.toml").read_text())
    results = {}
    for name in ["plan", *plan["required"]]:
        job = needs.get(name) if isinstance(needs, dict) else None
        status = job.get("result") if isinstance(job, dict) else None
        results[name] = (
            status if status in ("success", "failure", "skipped", "cancelled") else "missing"
        )
    return results


def main() -> int:
    try:
        needs = json.loads(os.environ.get("JOB_RESULTS", ""))
    except ValueError:
        needs = None
    results = evaluate(needs)
    print(" ".join(f"{job}={result}" for job, result in results.items()))
    return 0 if all(status == "success" for status in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
