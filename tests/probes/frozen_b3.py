"""Manual Mac-only companion to b3. No ordinary application, model or persistent HOME."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from scripts.macos import ROOT, SHELL, build, clean_env, verify_layout
from tests.probes.b3 import Case, selected


def frozen(app: Path, cases: dict[str, Case]) -> dict[str, list[int]]:
    payload = [[c.kind, c.line, c.question, c.key, c.fact] for c in cases.values()]
    with tempfile.TemporaryDirectory(dir="/tmp", prefix="h3-") as home:
        result = subprocess.run(
            [app / SHELL, "b3-selected"],
            cwd=home,
            env=clean_env(Path(home)),
            input=json.dumps(payload, ensure_ascii=False).encode() + b"\n",
            capture_output=True,
            timeout=60,
            check=True,
        )
        profile = Path(home) / "Library/Application Support/org.hestia.m3a.check"
        if (profile / "core.sock").exists() or not (profile / "stopped").is_file():
            raise RuntimeError("not_drained")
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or set(data) != {"stored", "correct", "off"}:
            raise ValueError("invalid_summary")
        for values in data.values():
            if (
                not isinstance(values, list)
                or not all(type(i) is int and 1 <= i <= 10 for i in values)
                or values != sorted(set(values))
            ):
                raise ValueError("invalid_positions")
        return data


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selected-stdin", action="store_true", required=True)
    parser.add_argument("--explicit-comparison", action="store_true")
    args = parser.parse_args()
    try:
        cases = selected(explicit_only=args.explicit_comparison)
        with tempfile.TemporaryDirectory(prefix="hestia-b3-build-") as tmp:
            app = build(Path(tmp).resolve(), ROOT / ".tools/uv/bin/uv", "check")
            verify_layout(app)
            report = frozen(app, cases)
    except Exception as exc:
        stage = type(exc).__name__
        if isinstance(exc, subprocess.CalledProcessError) and exc.stdout:
            if match := re.search(rb"^b3-stop=([a-z0-9-]+)$", exc.stdout, re.M):
                stage += ":" + match[1].decode()
        print(f"B3: frozen cross-check failed ({stage}); no score", file=sys.stderr)
        return 2
    print("B3 frozen:", json.dumps(report, sort_keys=True))
    return (
        0
        if len(report["stored"]) == len(report["off"]) == 10 and len(report["correct"]) >= 9
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
