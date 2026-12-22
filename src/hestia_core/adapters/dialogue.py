"""Mac-specific operations; never reachable from the projection probe."""

import asyncio
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from hestia_core.adapters.contracts import Contract
from hestia_core.adapters.deepseek import DeepSeek
from hestia_core.adapters.hermes import preview
from hestia_core.application.conversation import Conversation
from hestia_core.domain.control import Message, Session

KINDS = (
    "say",
    "retry",
    "switch_once",
    "dismiss",
    "dialogue",
    "bind_model",
    "revoke_model",
    "hermes_preview",
)


class DialogueAPI:
    def __init__(self, service: Conversation, contract: Contract) -> None:
        self.service = service
        self.contract = contract

    async def handle(self, session: Session, payload: bytes) -> Message:
        data = self.contract.decode(payload)
        kind = data["kind"]
        if kind == "dialogue":
            return {"ok": True, **await self.service.snapshot(session, int(str(data["offset"])))}
        if kind == "hermes_preview":
            await self.service.book.snapshot(session)
            return {
                "ok": True,
                "preview": await asyncio.to_thread(
                    preview, str(data["source"]), str(data["alias"])
                ),
            }
        if kind in ("bind_model", "revoke_model"):
            client = DeepSeek(str(data["token"])) if kind == "bind_model" else None
            await self.service.configure(
                session, str(data["epoch"]), str(data.get("role", "main")), client
            )
            return {"ok": True}
        if kind == "say":
            try:
                ZoneInfo(str(data["zone"]))
                str(data["text"]).encode()
            except ZoneInfoNotFoundError, OSError, ValueError:
                raise ValueError("invalid_window") from None
        return {"ok": True, "receipt": await self.service.submit(session, data)}
