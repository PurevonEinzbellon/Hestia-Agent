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
VERIFICATION_IDS = {"M1": "org.hestia.m1.verify", "M3": "org.hestia.m3a.verify"}


def require(ok: bool, code: str) -> None:
    if not ok:
        raise RuntimeError(code)


def verification_label(app: Path) -> str:
    require(
        app.parent.parent == ROOT / "build" and app.name == "Hestia.app",
        "verification_bundle_required",
    )
    for generation, label in VERIFICATION_IDS.items():
        if app.parent.name.startswith(f"Hestia {generation} verify "):
            info = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            require(
                info.get("CFBundleIdentifier") == label
                and info.get("CFBundleExecutable") == "Hestia",
                "wrong_verification_bundle",
            )
            helper = app / "Contents/Helpers/HestiaCore.app/Contents/Info.plist"
            core = plistlib.loads(helper.read_bytes())
            require(
                core.get("CFBundleIdentifier") == label + ".core"
                and core.get("CFBundleExecutable") == "HestiaCore",
                "wrong_verification_helper",
            )
            service = app / "Contents/Library/LaunchAgents" / f"{label}.core.plist"
            agent = plistlib.loads(service.read_bytes())
            require(agent.get("Label") == label + ".core", "wrong_agent_label")
            require(
                agent.get("BundleProgram")
                == "Contents/Helpers/HestiaCore.app/Contents/MacOS/HestiaCore",
                "wrong_agent_program",
            )
            return label
    raise RuntimeError("verification_bundle_required")


def running_agent(job: str, uid: int, label: str = VERIFICATION_IDS["M1"]) -> tuple[str, str]:
    require(label in VERIFICATION_IDS.values(), "wrong_verification_bundle")
    lines = [line.strip() for line in job.strip().splitlines()]
    require(bool(lines) and lines[0] == f"gui/{uid}/{label}.core = {{", "wrong_job")

    def field(name: str) -> str:
        prefix = name + " = "
        matches = [line[len(prefix) :] for line in lines if line.startswith(prefix)]
        return matches[0] if len(matches) == 1 else ""

    session = re.fullmatch(rf"gui/{uid} \[([0-9]+)\]", field("domain"))
    pid = field("pid")
    if not session or not re.fullmatch(r"[1-9][0-9]*", pid) or field("job state") != "running":
        raise RuntimeError("agent_not_running")
    require(field("parent bundle identifier") == label, "wrong_parent")
    return session[1], pid


def observe(app: Path) -> dict[str, str]:
    label = verification_label(app)
    service = f"gui/{os.getuid()}/{label}.core"
    # First observe launchd. A successful UI-assisted start is not login evidence.
    job = subprocess.check_output(["/bin/launchctl", "print", service], text=True, timeout=10)
    session, pid = running_agent(job, os.getuid(), label)
    executable = app / "Contents/MacOS/Hestia"
    helper = app / "Contents/Helpers/HestiaCore.app/Contents"
    subprocess.run(
        ["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True, timeout=15
    )
    reply = subprocess.check_output([executable, "status"], text=True, timeout=10).strip()
    require(
        reply == "mode=agent permission=2 tasks=1 notices=1 evidence=visible login=1",
        "unexpected_status",
    )
    db = Path.home() / "Library/Application Support" / label / "core.sqlite3"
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
        "core_sha256": hashlib.sha256((helper / "MacOS/HestiaCore").read_bytes()).hexdigest(),
        "native_sha256": hashlib.sha256(
            (helper / "Frameworks/HestiaNative.dylib").read_bytes()
        ).hexdigest(),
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
        "core_sha256",
        "native_sha256",
        "attempt_sha256",
        "submitted_delay_s",
        "observed_delay_s",
        "status",
    ):
        require(bool(before.get(key)) and before[key] == after.get(key), "changed_evidence")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=["validate", "before", "after"])
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    app = args.bundle.resolve(strict=True)
    if args.phase == "validate":
        label = verification_label(app)
        subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True, timeout=15
        )
        print(f"G15 layout only: {label}; no login or notification evidence")
        return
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
