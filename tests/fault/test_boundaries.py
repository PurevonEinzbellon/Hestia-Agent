"""G10: only synthetic markers, isolated processes and observable local recipients."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.adapters.ipc import Endpoint, frame
from hestia_core.adapters.projection import Snapshot, model_input, project
from hestia_core.bootstrap import SCHEMA, open_core
from hestia_core.domain.control import Message
from scripts.dev import checked_output
from tests.support.fixtures import VALID, FakeClock, FakeReceiver, wire
from tests.support.ipc import exchange

ROOT = Path(__file__).resolve().parents[2]
BODY = "SYNTHETIC-BODY"
TOKEN = "SYNTHETIC-SECRET"
CONTRACT = Contract(SCHEMA)


def test_process_paths_and_network(tmp_path: Path) -> None:
    for folder in ("test", "production", "dev", "home/.hermes"):
        (tmp_path / folder).mkdir(parents=True)
    configs = [
        tmp_path / name
        for name in ("production/config.json", "dev/config.json", "home/.hermes/config.yaml")
    ]
    for config in configs:
        config.write_text(TOKEN)
    (tmp_path / "test/redirect").symlink_to(tmp_path / "production", target_is_directory=True)
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path / "test"),
        "HERMES_HOME": str(tmp_path / "home/.hermes"),
        "HESTIA_PROFILE": "production",
        "HESTIA_TOKEN": TOKEN,
    }

    def run(*args: str) -> bytes:
        result = subprocess.run(
            [sys.executable, "-IB", *args], env=env, cwd=tmp_path, capture_output=True, timeout=15
        )
        checked_output(result.stdout + result.stderr)
        assert result.returncode == 0 and not result.stderr
        return result.stdout

    report = run(str(ROOT / "tests/support/isolation_probe.py"))
    assert json.loads(report) == {"network_disabled": 2, "path_disabled": 6}
    rows = [json.loads(line) for line in run("-m", "hestia_core").splitlines()]
    assert rows[0]["external"] is False and rows[-1]["closed"]
    assert all(config.read_text() == TOKEN for config in configs)
    assert not (tmp_path / "production/out.sqlite3").exists()
    assert {p.name for p in (tmp_path / "test").iterdir()} == {"allowed", "redirect"}


def test_offline_suite_guard() -> None:
    with pytest.raises(PermissionError, match="network_disabled"):
        socket.getaddrinfo("localhost", 80)


@pytest.mark.asyncio
async def test_only_allowed_model_input_and_safe_diagnostics(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, capfd: pytest.CaptureFixture[str]
) -> None:
    observed: list[Message] = []
    receiver = FakeReceiver()
    async with open_core(tmp_path, clock=FakeClock(), receiver=receiver) as core:
        endpoint = Endpoint(core)
        raw = wire(VALID["create"], body=BODY, token=TOKEN)
        failure = await exchange(endpoint, frame(raw))
        assert failure == {"kind": "rejected", "protocol_version": 1, "code": "invalid_contract"}
        assert not receiver.received
    # Even valid opaque identifiers must not reach the model or the lock screen.
    sample = Snapshot(
        wire(VALID["received"], request_id=BODY),
        wire(VALID["accepted"], request_id=BODY, receipt_id=TOKEN),
    )
    projection = project(CONTRACT, sample, "macos")
    for extra in ("draft", "has_draft", "token", "body", "location", "contact"):
        with pytest.raises(ContractError):
            observed.append(model_input(CONTRACT, wire(projection, **{extra: TOKEN})))
    observed.append(model_input(CONTRACT, wire(projection)))
    assert observed == [{"transfer_status": "received", "acceptance_status": "accepted"}]
    out, err = capfd.readouterr()
    checked_output((out + err + caplog.text + json.dumps([failure, observed])).encode())
    assert not out and not err and not caplog.records


def test_guard_detects_leaky_diagnostic_or_artifact() -> None:
    assert checked_output(b'{"count":1}') == b'{"count":1}'
    for marker in (TOKEN, BODY):
        with pytest.raises(ValueError, match="sensitive_output"):
            checked_output(json.dumps({"diagnostic": marker}).encode())
    workflow = (ROOT / ".github/workflows/check.yml").read_text()
    assert "upload-artifact" not in workflow


def test_rejected_argument_does_not_echo_input(tmp_path: Path) -> None:
    result = subprocess.run(
        [sys.executable, "-IB", "-m", "hestia_core", "--steps", "unsupported-step"],
        env={"PATH": os.defpath, "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        capture_output=True,
        timeout=10,
        cwd=tmp_path,
    )
    assert result.returncode == 2 and result.stderr == b"invalid_arguments\n" and not result.stdout
