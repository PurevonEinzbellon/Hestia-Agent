"""A respawn in the same GUI session must not pass as a fresh login."""

import os
import plistlib
from pathlib import Path
from unittest.mock import Mock

import pytest

from hestia_core.bootstrap import open_book
from hestia_core.domain.reminder import Notice
from scripts import g15
from scripts.g15 import compare, running_agent
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, T, alarm

BASE = dict(
    gui_session="first",
    pid="p1",
    app="a",
    client_sha256="c",
    core_sha256="h",
    native_sha256="n1",
    attempt_sha256="n",
    submitted_delay_s="0",
    observed_delay_s="1",
    status="ok",
)


def test_new_login_preserves_effect() -> None:
    compare(BASE, BASE | dict(gui_session="second", pid="p2"))


@pytest.mark.parametrize(
    "change",
    [
        dict(pid="p2"),
        dict(gui_session="second", attempt_sha256="other"),
        dict(gui_session="second", client_sha256="other"),
        dict(gui_session="second", core_sha256="other"),
        dict(gui_session="second", native_sha256="other"),
    ],
)
def test_reject_respawn_or_different_evidence(change: dict[str, str]) -> None:
    with pytest.raises(RuntimeError):
        compare(BASE, BASE | change)


JOB = """gui/501/org.hestia.m1.verify.core = {
    parent bundle identifier = org.hestia.m1.verify
    domain = gui/501 [100001]
    pid = 1234
    job state = running
}
"""


def test_agent_has_own_login_and_process() -> None:
    assert running_agent(JOB, 501) == ("100001", "1234")


@pytest.mark.parametrize(
    "job",
    [
        JOB.replace("running", "spawn failed"),
        JOB.replace("running", "exited"),
        JOB.replace("org.hestia.m1.verify", "org.hestia.m1"),
        JOB.replace("gui/501", "gui/502"),
        JOB.replace("pid = 1234", ""),
        JOB.replace("pid = 1234", "pid = 0"),
        JOB.replace("pid = 1234", "pid = 1234\n    pid = 1235"),
        JOB.replace("job state = running", "job state = exited\n    last job state = running"),
        JOB.replace("job state = running", "job state = exited\n    job state = running"),
        JOB.replace("parent bundle identifier", "prior parent bundle identifier"),
        JOB.replace("gui/501 [100001]", "gui/501 [100001]\n    domain = gui/501 [100002]"),
    ],
)
def test_registered_is_not_ready(job: str) -> None:
    with pytest.raises(RuntimeError):
        running_agent(job, 501)


def test_current_and_legacy_agents_cannot_validate_each_other() -> None:
    label = "org.hestia.m3a.verify"
    current = JOB.replace("org.hestia.m1.verify", label)
    assert running_agent(current, 501, label) == ("100001", "1234")
    for job in (
        JOB,
        current.replace(label, "org.hestia.m3a", 1),
        current.replace("running", "stopped"),
    ):
        with pytest.raises(RuntimeError):
            running_agent(job, 501, label)


def bundle(tmp_path: Path, generation: str) -> Path:
    label = g15.VERIFICATION_IDS[generation]
    app = tmp_path / "build" / f"Hestia {generation} verify test" / "Hestia.app"
    agents = app / "Contents/Library/LaunchAgents"
    agents.mkdir(parents=True)
    info = app / "Contents/Info.plist"
    agent = agents / f"{label}.core.plist"
    metadata = dict(
        Label=label + ".core",
        BundleProgram="Contents/Helpers/HestiaCore.app/Contents/MacOS/HestiaCore",
    )
    helper = app / "Contents/Helpers/HestiaCore.app/Contents/Info.plist"
    helper.parent.mkdir(parents=True)
    helper_info = dict(CFBundleIdentifier=label + ".core", CFBundleExecutable="HestiaCore")
    helper.write_bytes(plistlib.dumps(helper_info))
    info.write_bytes(plistlib.dumps(dict(CFBundleIdentifier=label, CFBundleExecutable="Hestia")))
    agent.write_bytes(plistlib.dumps(metadata))
    return app


@pytest.mark.parametrize("generation", ["M1", "M3"])
def test_validate_bundle_path_identity_and_program_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, generation: str
) -> None:
    monkeypatch.setattr(g15, "ROOT", tmp_path)
    app = bundle(tmp_path, generation)
    label = g15.VERIFICATION_IDS[generation]
    agent = app / "Contents/Library/LaunchAgents" / f"{label}.core.plist"
    metadata = plistlib.loads(agent.read_bytes())
    info = app / "Contents/Info.plist"
    helper = app / "Contents/Helpers/HestiaCore.app/Contents/Info.plist"
    helper_info = plistlib.loads(helper.read_bytes())
    assert g15.verification_label(app) == label
    for changed in (dict(CFBundleExecutable="other"), dict(CFBundleIdentifier="other")):
        helper.write_bytes(plistlib.dumps(helper_info | changed))
        with pytest.raises(RuntimeError, match="wrong_verification_helper"):
            g15.verification_label(app)
    helper.write_bytes(plistlib.dumps(helper_info))
    agent.write_bytes(plistlib.dumps(metadata | dict(BundleProgram="other")))
    with pytest.raises(RuntimeError, match="wrong_agent_program"):
        g15.verification_label(app)
    info.write_bytes(plistlib.dumps(dict(CFBundleIdentifier="org.hestia.m3a")))
    with pytest.raises(RuntimeError, match="wrong_verification_bundle"):
        g15.verification_label(app)


@pytest.mark.asyncio
async def test_observer_requires_matching_visible_database_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Real SQLite and a mock OS. Never inspect the logged-in user's service.
    commands = Mock()
    monkeypatch.setattr(g15, "subprocess", commands)
    monkeypatch.setattr(g15, "ROOT", tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert Path.home() == tmp_path
    app = bundle(tmp_path, "M3")
    label = g15.VERIFICATION_IDS["M3"]
    nested = app / "Contents/Helpers/HestiaCore.app/Contents"
    native = nested / "Frameworks/HestiaNative.dylib"
    for binary in (app / "Contents/MacOS/Hestia", nested / "MacOS/HestiaCore", native):
        binary.parent.mkdir(parents=True, exist_ok=True)
        binary.write_bytes(b"fixture")
    job = JOB.replace("gui/501", f"gui/{os.getuid()}").replace(g15.VERIFICATION_IDS["M1"], label)
    status = "mode=agent permission=2 tasks=1 notices=1 evidence=visible login=1"
    commands.check_output.side_effect = [
        job,
        status,
        job,
        status,
        job.replace("100001", "100002"),
        status,
        job.replace("100001", "100003"),
        status,
    ]
    profile = tmp_path / "Library/Application Support" / label
    profile.mkdir(parents=True)
    sink: list[Notice] = []
    clock = FakeClock()
    async with open_book(profile, clock=clock, submit=sink.append) as book:
        await book.handle(USER, alarm(once=True, schedule={"zone": "UTC", "due": T}))
        clock.advance_wall(2)
        await book.tick()
        assert await book.observe(sink[0].operation, "system")
        with pytest.raises(RuntimeError, match="missing_presentation"):
            g15.observe(app)
        clock.advance_wall(3)
        assert await book.observe(sink[0].operation, "visible")
    before = g15.observe(app)
    assert (before["submitted_delay_s"], before["observed_delay_s"]) == ("2", "5")
    compare(before, g15.observe(app))
    native.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="changed_evidence"):
        compare(before, g15.observe(app))
    assert all(c.args[0][1] in ("print", "status") for c in commands.check_output.call_args_list)
    assert all(c.args[0][1] == "--verify" for c in commands.run.call_args_list)
