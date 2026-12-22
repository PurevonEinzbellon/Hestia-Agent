"""G03: shared wire examples and fixed expectations, not a task executor."""

import json
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from hestia_core.adapters.contracts import Contract, ContractError, Message

ROOT = Path(__file__).resolve().parents[2] / "contracts"
EXAMPLES = ROOT / "examples/v1"
CONTRACT = Contract(ROOT / "v1/message.schema.json")
VALID: dict[str, Message] = json.loads((EXAMPLES / "valid.json").read_text())
INVALID: list[dict[str, Any]] = json.loads((EXAMPLES / "invalid.json").read_text())
PROJECTIONS: dict[str, list[Message]] = json.loads((EXAMPLES / "projections.json").read_text())


def decode(message: Message) -> Message:
    return CONTRACT.decode(json.dumps(message).encode())


@pytest.mark.parametrize(
    "name",
    [
        "create",
        "cancel",
        "query",
        "pending",
        "received",
        "accepted",
        "blocked",
        "registered",
        "unknown",
        "completed",
        "conflict",
    ],
)
def test_accept_and_reject_extra_field(name: str) -> None:
    message = VALID[name]
    assert decode(message) == message
    for key in message:
        with pytest.raises(ContractError):
            decode({k: v for k, v in message.items() if k != key})
    with pytest.raises(ContractError, match="^invalid_contract$"):
        decode({**message, "unrecognized": "SYNTHETIC-ONLY"})


def test_negative_inventory() -> None:
    assert len({case["id"] for case in INVALID}) == len(INVALID)
    assert {case["id"] for case in INVALID} == {
        "old-version",
        "future-cancel",
        "unknown-control",
        "unknown-command",
        "unknown-scope",
        "self-target",
        "missing-target",
        "null-intent",
        "owner-in-body",
        "invalid-calendar",
        "local-time",
        "wrong-type",
        "revision-overflow",
        "missing-attempt",
        "registered-as-completed",
        "unsafe-error",
        "pending-as-accepted",
        "private-draft",
        "unknown-completion",
        "duplicate-key",
        "non-finite",
        "float-version",
        "malformed",
    }


@pytest.mark.parametrize("case", INVALID, ids=[case["id"] for case in INVALID])
def test_reject(case: dict[str, Any]) -> None:
    raw = case["raw"] if "raw" in case else json.dumps(case["message"])
    with pytest.raises(ContractError) as failure:
        CONTRACT.decode(raw.encode())
    assert str(failure.value) == case["expected"]


@pytest.mark.parametrize("raw", [b"\xff", b"[]", b"null", b'{"x":{"key":1,"key":2}}'])
def test_not_a_message(raw: bytes) -> None:
    with pytest.raises(ContractError):
        CONTRACT.decode(raw)


@pytest.mark.parametrize(
    "time", [None, 0, "2026-12-22T08:00:00-00:00", "2026-12-22T08:00:00+08:60"]
)
def test_explicit_valid_offset(time: object) -> None:
    with pytest.raises(ContractError):
        decode({**VALID["create"], "occurred_at": time})


@settings(derandomize=True, max_examples=25)
@given(st.integers().filter(lambda v: v != 1))
def test_unknown_version_never_writes(version: int) -> None:
    with pytest.raises(ContractError):
        decode({**VALID["cancel"], "protocol_version": version})


def test_identity_boundaries() -> None:
    request = VALID["create"]
    control = VALID["cancel"]
    assert (
        request["request_id"] == control["target_request_id"] == VALID["query"]["target_request_id"]
    )
    assert control["request_id"] == VALID["blocked"]["request_id"] != request["request_id"]
    assert control["target_request_id"] == VALID["blocked"]["target_request_id"]
    assert request["intent_id"] == VALID["accepted"]["intent_id"] != request["request_id"]
    assert VALID["unknown"]["instance_id"] == VALID["registered"]["instance_id"]
    for field in ("request_id", "instance_id", "operation_id", "attempt_id"):
        assert VALID["completed"][field] == VALID["unknown"][field]
    assert VALID["completed"]["receipt_id"] != VALID["unknown"]["receipt_id"]


def test_visible_fields_match_receipts() -> None:
    # Each pair represents the same synthetic snapshot, never a single ordered status enum.
    states = {
        "pending": ("transfer_status", "pending_transfer"),
        "received": ("transfer_status", "received"),
        "accepted": ("acceptance_status", "accepted"),
        "registered": ("registration_status", "registered"),
        "unknown": ("effect_status", "effect_unknown"),
        "completed": ("effect_status", "completed"),
    }
    assert PROJECTIONS.keys() == states.keys()
    visible: Message = {
        "kind": "status_projection",
        "request_id": VALID["create"]["request_id"],
        "protocol_version": 1,
    }
    for name, (field, expected) in states.items():
        assert VALID[name][field] == expected
        assert VALID[name]["request_id"] == visible["request_id"]
        visible[field] = expected
        pair = PROJECTIONS[name]
        assert len(pair) == 2 and {p["client"] for p in pair} == {"macos", "android"}
        for projection in pair:
            assert decode(projection) == {**visible, "client": projection["client"]}
            with pytest.raises(ContractError):
                decode({**projection, "draft": "SYNTHETIC-ONLY"})


def test_same_request_distinct_expectations() -> None:
    cases = json.loads((EXAMPLES / "scenarios.json").read_text())
    assert set(cases) == {"retransmit", "cancel_first", "handoff_first"}
    assert {case["principal"] for case in cases.values()} == {"actor-a"}
    for case in cases.values():
        requests = [decode(VALID[key]) for key in case["inputs"] if key != "handoff"]
        assert requests.count(VALID["create"]) == 2
        assert requests[-1] == VALID["query"]
        assert all(decode(VALID[key]) for key in case["expected"]["receipts"])
    repeat, early, late = (cases[key] for key in ("retransmit", "cancel_first", "handoff_first"))
    assert repeat["inputs"] == ["create", "create", "query"]
    assert repeat["expected"] == {
        "receipts": ["accepted", "accepted"],
        "new_tasks": 1,
        "handoffs": 0,
    }
    assert early["inputs"] == ["cancel", "create", "create", "query"]
    assert early["expected"] == {"receipts": ["blocked"], "new_tasks": 0, "handoffs": 0}
    assert late["inputs"] == ["create", "handoff", "cancel", "create", "query"]
    assert late["expected"] == {
        "receipts": ["accepted", "blocked", "unknown"],
        "new_tasks": 1,
        "handoffs": 1,
        "next_step": "reconcile_original",
    }
