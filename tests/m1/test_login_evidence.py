"""A respawn in the same GUI session must not pass as a fresh login."""

import pytest

from scripts.g15 import compare, running_agent

BASE = dict(
    gui_session="first",
    pid="p1",
    app="a",
    client_sha256="c",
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
    ],
)
def test_registered_is_not_ready(job: str) -> None:
    with pytest.raises(RuntimeError):
        running_agent(job, 501)
