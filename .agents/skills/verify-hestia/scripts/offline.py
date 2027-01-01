#!/usr/bin/env python3
"""Run one existing Hestia portable suite, not app or device probes."""
import argparse
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[4]
SUITES = {
    "m1": ["tests/m1"],
    "m2": ["tests/m2"],
    "memory": ["tests/m3a", "tests/m3b", "tests/m3c", "tests/m3d"],
    "m5": ["tests/m5"],
    "b5": ["tests/m5/test_b5_evidence.py"],
}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("suite", choices=SUITES)
    suite = parser.parse_args().suite
    interpreter = ROOT / ".venv/bin/python"
    for path in [interpreter, ROOT / "tools/checks.toml", ROOT / "tests/conftest.py"]:
        if not path.is_file():
            parser.error(f"missing {path}")
    with tempfile.TemporaryDirectory(prefix="hestia-offline-") as tmp:
        env = dict(PATH=os.defpath, HOME=tmp, TMPDIR=tmp, LANG="en_US.UTF-8",
                   PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
        command = [str(interpreter), "-EBs", "-m", "pytest", "-q", "--tb=short",
                   "-p", "pytest_asyncio.plugin", "-p", "no:cacheprovider", *SUITES[suite]]
        result = subprocess.run(command, cwd=ROOT, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.STDOUT, text=True)
        print(result.stdout, end="")
        if result.returncode:
            raise SystemExit(result.returncode)
        if not re.search(r"HESTIA_SEMANTICS passed=[1-9][0-9]* sha256=[0-9a-f]{64}", result.stdout):
            raise SystemExit("Missing non-empty Hestia test evidence")
    print(f"PASS offline:{suite}; no app/device evidence, no B5 release decision")


if __name__ == "__main__":
    main()
