"""Visible facts for one already scoped synthetic request and one intent."""

import json
from dataclasses import dataclass

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.domain.control import Message


@dataclass(frozen=True)
class Snapshot:
    transfer: bytes
    acceptance: bytes | None = None
    registration: bytes | None = None
    effect: bytes | None = None


def project(contract: Contract, source: Snapshot, client: str) -> Message:
    """Select only receipt facts; never infer registration or completion from acceptance."""
    transfer = contract.decode(source.transfer)
    if transfer["kind"] != "transfer_status":
        raise ContractError("wrong_receipt")
    visible: Message = {
        "protocol_version": 1,
        "kind": "status_projection",
        "client": client,
        "request_id": transfer["request_id"],
        "transfer_status": transfer["transfer_status"],
    }
    instance = None
    for raw, kind, field in (
        (source.acceptance, "acceptance_receipt", "acceptance_status"),
        (source.registration, "registration_status", "registration_status"),
        (source.effect, "effect_receipt", "effect_status"),
    ):
        if raw is None:
            continue
        fact = contract.decode(raw)
        if fact["kind"] != kind or fact["request_id"] != visible["request_id"]:
            raise ContractError("wrong_receipt")
        if instance is not None and fact.get("instance_id") != instance:
            raise ContractError("wrong_instance")
        instance = fact.get("instance_id")
        visible[field] = fact[field]
    return contract.decode(json.dumps(visible).encode())


def model_input(contract: Contract, projection: bytes) -> Message:
    """No free text, opaque identifiers, client or transport metadata at the model boundary."""
    visible = contract.decode(projection)
    if visible["kind"] != "status_projection":
        raise ContractError("wrong_projection")
    return {
        key: visible[key]
        for key in ("transfer_status", "acceptance_status", "registration_status", "effect_status")
        if key in visible
    }
