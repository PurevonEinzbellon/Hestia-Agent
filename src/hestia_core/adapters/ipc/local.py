"""A private, per-installation Unix listener. One verified connection, one operation."""

import asyncio
import sqlite3
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from uuid import uuid4

from hestia_core.adapters.contracts import decode_object
from hestia_core.adapters.dialogue import KINDS, DialogueAPI
from hestia_core.adapters.ipc import _send, read_frame
from hestia_core.adapters.mac import Mac
from hestia_core.adapters.reminder import ReminderContract
from hestia_core.application.reminders import Book
from hestia_core.domain.control import Message, Session


class LocalEndpoint:
    def __init__(
        self,
        book: Book,
        mac: Mac,
        contract: ReminderContract,
        marker: Path,
        mode: str,
        dialogue: DialogueAPI | None = None,
    ) -> None:
        self.dialogue = dialogue
        self.book = book
        self.mac = mac
        self.contract = contract
        self.marker = marker
        self.mode = mode
        self.generation = uuid4().hex
        self.finished = asyncio.Event()
        self.busy = 0

    async def exchange(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> Message:
        fd = writer.get_extra_info("socket").fileno()
        if not await asyncio.to_thread(self.mac.verify, fd):
            raise PermissionError
        nonce = uuid4().hex
        hello: Message = {
            "protocol_version": 1,
            "capability": "mac_memory_v1" if self.dialogue else "local_reminders_v1",
            "generation": self.generation,
            "nonce": nonce,
        }
        await _send(writer, hello)
        reply = decode_object(await read_frame(reader))
        if type(reply.get("protocol_version")) is not int or reply != hello:
            raise PermissionError
        session = Session(self.book.principal, nonce, self.book.clock.now() + timedelta(seconds=15))
        payload = await read_frame(reader)
        command = decode_object(payload)
        kind = command.get("kind")
        if type(command.get("protocol_version")) is not int or command["protocol_version"] != 1:
            raise ValueError("incompatible_protocol")
        if kind in KINDS and self.dialogue:
            return await self.dialogue.handle(session, payload)
        if kind == "snapshot" and set(command) == {"kind", "protocol_version", "offset"}:
            offset = command["offset"]
            if type(offset) is not int or not 0 <= offset <= 2147483647:
                raise ValueError("bad_offset")
            view = await self.book.snapshot(session, offset)
            return {"ok": True, "mode": self.mode, "permission": self.mac.authorization(), **view}
        if set(command) == {"protocol_version", "kind"}:
            if kind == "authorize_notifications":
                await self.book.snapshot(session)
                return {"ok": True, "permission": self.mac.authorization(request=True)}
            if kind in ("shutdown", "switch"):
                await self.book.drain(session)
                if kind == "shutdown":
                    self.marker.write_text(str(self.mac.session))
                return {"ok": True, "drained": True}
        receipt = await self.book.handle(session, self.contract.action(payload))
        return {"ok": True, "receipt": receipt}

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self.busy >= 32:
            writer.close()
            return
        self.busy += 1
        try:
            try:
                reply: Message = await self.exchange(reader, writer)
            except PermissionError:
                return
            except ValueError as exc:
                # Only public classification strings ever cross the boundary.
                code = str(exc)
                if code not in {
                    "duplicate_binding",
                    "credential_in_speech",
                    "invalid_profile",
                    "invalid_credential",
                    "not_available",
                    "attempt_limit",
                    "invalid_window",
                    "outside_window",
                    "stale_revision",
                    "request_conflict",
                    "not_found",
                    "expired_window",
                    "once_used",
                    "no_remaining_stage",
                    "closed_task",
                    "restore_isolated",
                    "no_active_alarm",
                    "invalid_title",
                    "invalid_memory",
                    "duplicate_memory",
                    "review_required",
                    "invalid_transition",
                }:
                    code = "invalid_command"
                reply = {"ok": False, "code": code}
            except OSError, sqlite3.Error, RuntimeError:
                reply = {"ok": False, "code": "service_unavailable"}
            await _send(writer, reply)
        except ConnectionError, TimeoutError:
            pass
        finally:
            self.busy -= 1
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
            if self.book.closing:
                self.finished.set()
