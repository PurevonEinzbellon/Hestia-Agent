"""G09: independently project facts, then check the same native consumer vectors."""

import json
from dataclasses import replace

import pytest

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.adapters.projection import Snapshot, model_input, project
from hestia_core.bootstrap import SCHEMA
from scripts.consumers import cases
from tests.support.fixtures import EXAMPLES, VALID, wire

CONTRACT = Contract(SCHEMA)
GOLDEN = json.loads((EXAMPLES / "projections.json").read_bytes())
ACCEPTED = Snapshot(wire(VALID["received"]), wire(VALID["accepted"]))
REGISTERED = replace(ACCEPTED, registration=wire(VALID["registered"]))


@pytest.mark.parametrize("client", ["macos", "android"])
def test_generate_from_receipts(client: str) -> None:
    snapshots = {
        "pending": Snapshot(wire(VALID["pending"])),
        "received": Snapshot(wire(VALID["received"])),
        "accepted": ACCEPTED,
        "registered": REGISTERED,
        "unknown": replace(REGISTERED, effect=wire(VALID["unknown"])),
        "completed": replace(REGISTERED, effect=wire(VALID["completed"])),
    }
    assert snapshots.keys() == GOLDEN.keys()
    for name, snapshot in snapshots.items():
        projection = project(CONTRACT, snapshot, client)
        assert projection == next(row for row in GOLDEN[name] if row["client"] == client)
    direct = project(CONTRACT, replace(ACCEPTED, effect=wire(VALID["unknown"])), client)
    assert "registration_status" not in direct and direct["effect_status"] == "effect_unknown"


@pytest.mark.parametrize("client", ["macos", "android"])
def test_shared_consumer_cases(client: str) -> None:
    checks = list(cases(client))
    assert len({key for key, _, _ in checks}) == len(checks) == 30
    assert sum(value != "rejected" for _, _, value in checks) == 8
    for name, raw, expected in checks:
        try:
            p = CONTRACT.decode(raw)
            accepted = p["kind"] == "status_projection" and p["client"] == client
        except ContractError:
            accepted = False
        assert accepted == (expected != "rejected"), name


@pytest.mark.parametrize(
    "bad",
    [
        replace(ACCEPTED, transfer=wire(VALID["pending"])),
        replace(ACCEPTED, transfer=wire(VALID["registered"])),
        replace(ACCEPTED, acceptance=wire(VALID["accepted"], request_id="another")),
        replace(REGISTERED, acceptance=None),
        replace(REGISTERED, registration=wire(VALID["accepted"])),
        replace(REGISTERED, effect=wire(VALID["completed"], instance_id="another")),
    ],
)
def test_fail_closed_on_mixed_evidence(bad: Snapshot) -> None:
    with pytest.raises(ContractError):
        project(CONTRACT, bad, "android")


def test_no_model_access_to_unprojected_receipt() -> None:
    with pytest.raises(ContractError, match="wrong_projection"):
        model_input(CONTRACT, wire(VALID["accepted"]))
