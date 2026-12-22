"""G11 offline controls. No WindowServer, handset, external network or provider."""

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.adapters.projection import Snapshot, model_input, project
from hestia_core.bootstrap import SCHEMA, open_core
from hestia_core.domain.control import Message
from tests.support.fixtures import ACTOR, CREATE, EXAMPLES, VALID, FakeClock, FakeReceiver, wire

CONTRACT = Contract(SCHEMA)
AGENT_STUB = Path(__file__).resolve().parents[1] / "support/profile_probe.py"


@pytest.mark.asyncio
async def test_manual_core_and_second_launcher(tmp_path: Path) -> None:
    def launch(directory: Path) -> bytes:
        process = subprocess.run(
            [sys.executable, "-IB", AGENT_STUB],
            cwd=directory,
            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
            check=True,
            capture_output=True,
            timeout=15,
        )
        assert not process.stderr
        return process.stdout

    profile, other = tmp_path / "manual", tmp_path / "other"
    other.mkdir()
    clock, sink = FakeClock(), FakeReceiver()
    async with open_core(profile, clock=clock, receiver=sink) as manual:
        initial = await manual.handle(ACTOR, CREATE)
        assert await asyncio.to_thread(launch, profile) == b"busy\n"
        assert await asyncio.to_thread(launch, other) == b"owned\n"
        assert await manual.handle(ACTOR, CREATE) == initial
    assert await asyncio.to_thread(launch, profile) == b"owned\n"
    async with open_core(profile, clock=clock, receiver=sink) as reopened:
        assert await reopened.handle(ACTOR, CREATE) == initial
    assert not sink.received


def test_phone_registration_is_not_effect_evidence() -> None:
    received = wire(VALID["received"])
    accepted = wire(VALID["accepted"])
    before = project(CONTRACT, Snapshot(received, accepted), "android")
    assert "registration_status" not in before and "effect_status" not in before
    registered = project(
        CONTRACT, Snapshot(received, accepted, wire(VALID["registered"])), "android"
    )
    assert registered == {**before, "registration_status": "registered"}
    with pytest.raises(ContractError, match="wrong_receipt"):
        project(
            CONTRACT,
            Snapshot(received, accepted, wire(VALID["registered"], request_id="unrelated")),
            "android",
        )


@pytest.mark.asyncio
async def test_withheld_return_and_same_identity_retry(tmp_path: Path) -> None:
    # Withhold a local result, not a real network packet. No relay can attest to acceptance.
    pending = Snapshot(wire(VALID["pending"]))
    received = wire(VALID["received"])
    for source in (pending, Snapshot(received)):
        view = project(CONTRACT, source, "android")
        assert "acceptance_status" not in view
    clock, sink = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=sink) as core:
        first = await core.handle(ACTOR, CREATE)
    assert project(CONTRACT, pending, "android")["transfer_status"] == "pending_transfer"
    async with open_core(tmp_path, clock=clock, receiver=sink) as reopened:
        retry = await reopened.handle(ACTOR, CREATE)
    assert retry.receipts == first.receipts and len(retry.receipts) == 1
    view = project(CONTRACT, Snapshot(received, wire(retry.receipts[0])), "android")
    assert view["acceptance_status"] == "accepted" and "registration_status" not in view
    assert not sink.received


@pytest.mark.parametrize("client", ["macos", "android"])
def test_model_receiver_exact_fields(client: str) -> None:
    examples = json.loads((EXAMPLES / "projections.json").read_bytes())
    received: list[Message] = []

    def submit(payload: bytes) -> None:
        # Observe the serialized result, not the pre-filter input or a list of key names.
        received.append(json.loads(wire(model_input(CONTRACT, payload))))

    for state in ("pending", "received", "accepted", "registered", "unknown", "completed"):
        projection = next(p for p in examples[state] if p["client"] == client)
        submit(wire(projection, request_id="SYNTHETIC-BODY"))
        with pytest.raises(ContractError):
            submit(wire(projection, token="SYNTHETIC-SECRET"))
    accepted: Message = {"transfer_status": "received", "acceptance_status": "accepted"}
    registered = {**accepted, "registration_status": "registered"}
    assert received == [
        {"transfer_status": "pending_transfer"},
        {"transfer_status": "received"},
        accepted,
        registered,
        {**registered, "effect_status": "effect_unknown"},
        {**registered, "effect_status": "completed"},
    ]
