"""Strict Mac-only extension. Android and the M0 probe do not negotiate this capability."""

import hashlib
import json
from datetime import UTC, datetime
from typing import Any, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.domain.control import Command
from hestia_core.domain.reminder import Action, Schedule


class ReminderContract(Contract):
    def action(self, payload: bytes) -> Action:
        data = cast(dict[str, Any], self.decode(payload))
        request = data["request_id"]
        if request == data.get("target"):
            raise ContractError("self_target")
        title = data.get("title", "").strip()
        if "title" in data and (not title or not title.isprintable()):
            raise ContractError("invalid_title")
        anchor = data["occurred_at"]
        schedule = None
        if "schedule" in data:
            args = data["schedule"].copy()
            if "after" in args:
                args["due"] = anchor + args.pop("after")
            try:
                ZoneInfo(args["zone"])
                schedule = Schedule(anchor=anchor, **args)
            except ZoneInfoNotFoundError, ValueError, OSError:
                raise ContractError("invalid_window") from None
        kind = {
            "alarm": "create_request",
            "memo": "create_request",
            "cancel": "cancel_request",
        }.get(data["kind"], data["kind"])
        digest = hashlib.sha256(
            json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        cmd = Command(
            kind,
            request,
            data.get("target", request),
            datetime.fromtimestamp(anchor, UTC),
            digest,
            ("local",) if kind == "create_request" else (),
        )
        return Action(
            cmd,
            title,
            schedule,
            data.get("once", False),
            data.get("revision", 0),
            data.get("until"),
        )
