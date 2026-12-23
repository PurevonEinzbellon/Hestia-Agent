"""Additional manual Mac check. Never invoked by CI; optional paid probe uses stdin."""

import argparse
import subprocess
import tempfile
from pathlib import Path

from scripts.macos import ROOT, SHELL, build, clean_env, verify_layout


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--authorized-flash", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="hestia-review-") as stage:
        app = build(Path(stage).resolve(), ROOT / ".tools/uv/bin/uv", "check")
        verify_layout(app)
        output = Path(tempfile.mkdtemp(dir=ROOT / "build", prefix="B2 review "))
        with tempfile.TemporaryDirectory(dir="/tmp", prefix="h2-") as home:
            subprocess.run(
                [app / SHELL, "review-window"],
                env=clean_env(Path(home)),
                cwd=output,
                check=True,
                timeout=25,
            )
        print(output / "Hestia-review.png", flush=True)
        print(output / "Hestia-memory.png", flush=True)
        if args.authorized_flash:
            with (
                tempfile.TemporaryDirectory(dir="/tmp", prefix="h2-") as home,
                args.authorized_flash.open("rb") as key,
            ):
                subprocess.run(
                    [app / SHELL, "live-flash"],
                    env=clean_env(Path(home)),
                    stdin=key,
                    cwd=home,
                    check=True,
                    timeout=60,
                )


if __name__ == "__main__":
    main()
