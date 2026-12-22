"""Decode a single v1 business payload. No framing, authentication or side effects."""

import hashlib
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Never, cast

from jsonschema import Draft202012Validator, FormatChecker
from referencing import Registry

from hestia_core.domain.control import Command
from hestia_core.domain.control import Message as Message


class ContractError(ValueError):
    """Stable diagnostic code; never include input, a path or a validation trace."""


def _unique_fields(pairs: list[tuple[str, object]]) -> Message:
    fields: Message = {}
    for name, value in pairs:
        if name in fields:
            raise ContractError("duplicate_key")
        fields[name] = value
    return fields


def _invalid_number(_: str) -> Never:
    # v1 only has bounded integer fields. Do not coerce 1.0 or 1e0 to version 1.
    raise ContractError("invalid_number")


def _valid_time(value: object) -> bool:
    if not isinstance(value, str):
        return True  # JSON Schema handles the type separately.
    parsed = datetime.fromisoformat(value)
    if value.endswith("-00:00") or parsed.utcoffset() is None:
        return False
    parsed.astimezone(UTC)  # Also require a representable UTC instant.
    return True


def decode_object(payload: bytes) -> Message:
    try:
        value = json.loads(
            payload.decode("utf-8"),
            object_pairs_hook=_unique_fields,
            parse_constant=_invalid_number,
            parse_float=_invalid_number,
        )
    except ContractError:
        raise
    except ValueError, RecursionError:
        raise ContractError("invalid_json") from None
    if not isinstance(value, dict):
        raise ContractError("invalid_contract")
    return value


class Contract:
    def __init__(self, schema_path: Path) -> None:
        schema = json.loads(schema_path.read_bytes(), object_pairs_hook=_unique_fields)
        Draft202012Validator.check_schema(schema)
        formats = FormatChecker(formats=[])
        formats.checks("date-time", raises=(ValueError, OverflowError))(_valid_time)
        # An empty, non-retrieving registry permits internal fragments, not remote loads.
        self._validator = Draft202012Validator(schema, format_checker=formats, registry=Registry())

    def decode(self, payload: bytes) -> Message:
        message = decode_object(payload)
        if not self._validator.is_valid(message):
            raise ContractError("invalid_contract")
        if "request_id" in message and message["request_id"] == message.get("target_request_id"):
            raise ContractError("self_target")
        return message

    def command(self, payload: bytes) -> Command:
        message = self.decode(payload)
        kind = str(message["kind"])
        if kind not in {"create_request", "cancel_request", "query_status"}:
            raise ContractError("not_a_command")
        request_id = str(message["request_id"])
        intents: tuple[str, ...] = ()
        if kind == "create_request":
            intents = (
                (str(message["intent_id"]),)
                if "intent_id" in message
                else tuple(cast(list[str], message["intent_ids"]))
            )
        canonical = json.dumps(message, sort_keys=True, separators=(",", ":")).encode()
        return Command(
            kind,
            request_id,
            str(message.get("target_request_id", request_id)),
            datetime.fromisoformat(str(message["occurred_at"])),
            hashlib.sha256(canonical).hexdigest(),
            intents,
            str(message["intent_id"]) if message.get("scope") == "one_intent" else None,
        )
