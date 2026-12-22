"""G02: independently mutate a disposable manifest, never the repository lock."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_offline_lock_drift(tmp_path: Path) -> None:
    uv = os.environ.get("HESTIA_UV") or shutil.which("uv") or str(ROOT / ".tools/uv/bin/uv")
    for name in ("uv.lock", "pyproject.toml", ".python-version"):
        shutil.copyfile(ROOT / name, tmp_path / name)
    lock = tmp_path / "uv.lock"
    original = lock.read_bytes()

    def verify() -> int:
        return subprocess.run(
            [
                uv,
                "--no-config",
                "lock",
                "--check",
                "--offline",
                "--no-python-downloads",
                "--python",
                sys.executable,
            ],
            cwd=tmp_path,
            check=False,
        ).returncode

    assert verify() == 0
    project = tmp_path / "pyproject.toml"
    declaration = project.read_text()
    project.write_text(declaration.replace("jsonschema==4.26.0", "jsonschema==4.25.1", 1))
    assert verify() != 0
    assert lock.read_bytes() == original
    project.write_text(declaration)
    assert verify() == 0
