"""Observe an existing G15 verification agent. Never start, register or notify."""

import argparse
import hashlib
import json
import os
import plistlib
import re
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LABEL = "org.hestia.m1.verify"


def require(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeError(code)


def running_agent(job: str, uid: int) -> tuple[str, str]:
    session = re.search(rf"^\s*domain = gui/{uid} \[(\d+)\]$", job, re.MULTILINE)
    pid = re.search(r"^\s*pid = (\d+)$", job, re.MULTILINE)
    if not session or not pid or "job state = running" not in job:
        raise RuntimeError("agent_not_running")
    require(f"parent bundle identifier = {LABEL}\n" in job, "wrong_parent")
    return session[1], pid[1]


def observe(app: Path) -> dict[str, str]:
    service = f"gui/{os.getuid()}/{LABEL}.core"
    # First observe launchd. A successful UI-assisted start is not login evidence.
    job = subprocess.check_output(["/bin/launchctl", "print", service], text=True, timeout=10)
    session, pid = running_agent(job, os.getuid())
    info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    require(info.get("CFBundleIdentifier") == LABEL, "wrong_verification_bundle")
    executable = app / "Contents/MacOS/Hestia"
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True, timeout=15
    )
    reply = subprocess.check_output([executable, "status"], text=True, timeout=10).strip()
    require(
        reply == "mode=agent permission=2 tasks=1 notices=1 evidence=visible login=1",
        "unexpected_status",
    )
    db = Path.home() / "Library/Application Support" / LABEL / "core.sqlite3"
    with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, autocommit=True)) as conn:
        rows = conn.execute("""SELECT operation, attempt, submitted-json_extract(body,'$.schedule.due'),
            observed-submitted, result, wake FROM notices JOIN reminders USING(principal,target)""").fetchall()
    require(len(rows) == 1, "wrong_effect_count")
    operation, attempt, latency, confirmation, result, wake = rows[0]
    require(
        result == "visible" and wake is None and 0 <= latency <= latency + confirmation <= 60,
        "missing_presentation",
    )
    return {
        "gui_session": session,
        "pid": pid,
        "app": app.relative_to(ROOT).as_posix(),
        "client_sha256": hashlib.sha256(executable.read_bytes()).hexdigest(),
        "attempt_sha256": hashlib.sha256(f"{operation}:{attempt}".encode()).hexdigest(),
        "submitted_delay_s": str(latency),
        "observed_delay_s": str(latency + confirmation),
        "status": reply,
    }


def compare(before: dict[str, str], after: dict[str, str]) -> None:
    require(before["gui_session"] != after["gui_session"], "same_login_session")
    for key in (
        "app",
        "client_sha256",
        "attempt_sha256",
        "submitted_delay_s",
        "observed_delay_s",
        "status",
    ):
        require(before[key] == after[key], "changed_evidence")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["before", "after"])
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    app = args.bundle.resolve(strict=True)
    require(
        app.is_relative_to(ROOT / "build")
        and app.parent.name.startswith("Hestia M1 verify ")
        and app.name == "Hestia.app",
        "verification_bundle_required",
    )
    snapshot = observe(app)
    if args.phase == "after":
        compare(json.loads((app.parent / "before.json").read_text()), snapshot)
    with (app.parent / (args.phase + ".json")).open("x") as stream:
        json.dump(snapshot, stream, indent=2)
    print(
        args.phase,
        snapshot["status"],
        "submitted_s=" + snapshot["submitted_delay_s"],
        "observed_s=" + snapshot["observed_delay_s"],
    )


if __name__ == "__main__":
    main()
