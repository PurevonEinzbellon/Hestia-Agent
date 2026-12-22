"""Both source entry points run in disposable development directories."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "entry", [["-m", "hestia_core"], ["hestia-core"]], ids=["module", "console"]
)
def test_standalone_core(tmp_path: Path, entry: list[str]) -> None:
    launch = (
        [sys.executable, "-IB", *entry]
        if entry[0] == "-m"
        else [str(Path(sys.prefix) / "bin" / entry[0])]
    )
    directory = tmp_path / "isolated dev"
    directory.mkdir()

    def simulate(*steps: str) -> list[dict[str, object]]:
        result = subprocess.run(
            [*launch, "--steps", *steps],
            check=True,
            timeout=15,
            capture_output=True,
            text=True,
            cwd=directory,
            env={
                "PATH": os.defpath,
                "HOME": str(tmp_path),
                "TMPDIR": str(directory),
                "PYTHONDONTWRITEBYTECODE": "1",
            },
        )
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        assert rows[0]["external"] is False and rows[-1]["closed"] is True
        assert not list(directory.iterdir())
        return rows[1:-1]

    blocked = simulate("cancel", "reopen", "create", "handoff", "status")
    assert blocked[1] == {"step": "reopen"}
    assert blocked[-1]["state"] == "blocked" and blocked[-1]["handoffs"] == 0
    late = simulate("create", "handoff", "cancel", "reopen", "create", "handoff", "status")
    assert late[-1]["effect"] == "effect_unknown" and late[-1]["handoffs"] == 1
