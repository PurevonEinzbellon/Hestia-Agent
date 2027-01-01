"""M5C: one explicitly shared development alarm per paired installation.

The reminder, its acceptance and the phone's controls all belong to Book.
A saved receipt is evidence of storage only, never permission to execute.
"""

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from uuid import uuid4

from hestia_core.application.core import _receipt
from hestia_core.application.ports import Ledger
from hestia_core.application.reminders import Book
from hestia_core.domain.control import Command, Key, Session
from hestia_core.domain.reminder import Action, Reminder

STAMP = r"1\.m5c-[0-9a-f]{32}\.[0-9a-f]{32}\.[0-9a-f]{32}\.[1-9][0-9]{0,9}\.[1-9][0-9]{0,9}\.(?:0|[1-9][0-9]{0,9})"


@dataclass(frozen=True)
class Event:
    request_id: str
    task_id: str
    instance_id: str
    operation_id: str
    acceptance_id: str
    revision: int
    control_version: int
    generation: int
    phase: str
    device_id: str | None
    assigned_revision: int
    assigned_control: int
    activate_by: int | None
    due: int
    valid_until: int
    acknowledged: bool
    stopped: bool
    cancelled: bool
    registration_id: str | None
    saved_id: str | None

    @property
    def stamp(self) -> str:
        return (
            f"1.{self.request_id}.{self.instance_id}.{self.operation_id}."
            f"{self.revision}.{self.control_version}.{self.generation}"
        )

    @property
    def closed(self) -> bool:
        return self.cancelled or self.stopped


@dataclass(frozen=True)
class Result:
    event: Event
    outcome: str = "current"
    control_id: str | None = None


def _identity(session: Session, argument: str) -> str:
    return "m5c." + hashlib.sha256(f"{session.session_id} {argument}".encode()).hexdigest()


class Reconciliation:
    def __init__(
        self, book: Book, decode: Callable[[bytes], Action], *, due_seconds: int = 600
    ) -> None:
        if type(due_seconds) is not int or not 60 <= due_seconds <= 3600:
            raise ValueError("invalid_probe_due_seconds")
        self.book, self.decode = book, decode
        self.due_seconds = due_seconds

    def _session(self, peer: str) -> Session:
        if not re.fullmatch("[0-9a-f]{64}", peer):
            raise PermissionError("missing_installation")
        return Session(
            self.book.principal, "m5c:" + peer, self.book.clock.now() + timedelta(minutes=1)
        )

    def _action(self, kind: str, request_id: str, **fields: object) -> Action:
        return self.decode(
            json.dumps(
                dict(
                    protocol_version=1,
                    kind=kind,
                    request_id=request_id,
                    occurred_at=int(self.book.clock.now().timestamp()),
                    **fields,
                )
            ).encode()
        )

    def _current(self, ledger: Ledger, session: Session) -> Event | None:
        self.book.verify(ledger, session, control=True)
        if self.book.store.quarantined:
            raise ValueError("restore_isolated")
        offset = 0
        while page := ledger.tasks(session.principal, offset):
            for task in page:
                if not re.fullmatch("m5c-[0-9a-f]{32}", task.target):
                    continue
                entry = ledger.entry(Key(session.principal, task.target))
                if entry and entry.source.session_id == session.session_id:
                    return self._event(ledger, session, task)
            offset += len(page)
        return None

    def _event(self, ledger: Ledger, session: Session, task: Reminder) -> Event:
        key = Key(session.principal, task.target)
        acceptance = ledger.entry(key)
        [intent] = ledger.snapshot(key)
        handoff = task.handoff
        if (
            not acceptance
            or acceptance.source.session_id != session.session_id
            or not task.schedule
            or not intent.task_id
            or not intent.instance_id
            or not intent.operation_id
            or intent.intent_id != "local"
            or handoff.phase not in ("mac_owned", "yielded", "phone_active", "phone_verified")
            or (handoff.device_id and session.session_id != "m5c:" + handoff.device_id)
        ):
            raise ValueError("not_shared")
        [receipt] = acceptance.receipts
        if receipt["kind"] != "acceptance_receipt" or receipt["task_id"] != intent.task_id:
            raise ValueError("bad_acceptance")
        event = Event(
            task.target,
            intent.task_id,
            intent.instance_id,
            intent.operation_id,
            str(receipt["receipt_id"]),
            task.revision,
            task.control_version,
            handoff.generation,
            handoff.phase,
            handoff.device_id,
            handoff.task_revision,
            handoff.control_version,
            handoff.activate_by,
            task.schedule.due,
            task.end,
            task.acknowledged,
            task.stopped,
            task.status == "cancelled",
            handoff.registration_id,
            None,
        )
        saved = ledger.entry(Key(session.principal, _identity(session, event.stamp)))
        if not saved:
            return event
        [proof] = saved.receipts
        if (
            saved.source.session_id != session.session_id
            or proof["kind"] != "phone_saved"
            or proof["stamp"] != event.stamp
        ):
            raise ValueError("bad_receipt")
        return replace(event, saved_id=str(proof["receipt_id"]))

    async def current(self, peer: str) -> Event | None:
        session = self._session(peer)
        return await self.book.store.transaction(lambda ledger: self._current(ledger, session))

    async def local(self, peer: str, verb: str, stamp: str, authorized: Callable[[], bool]) -> None:
        """Only the Mac panel may create, cancel or exercise phase 1."""
        session = self._session(peer)

        def change(ledger: Ledger) -> Event | None:
            current = self._current(ledger, session)
            if not authorized() or (current.stamp if current else "-") != stamp:
                raise ValueError("stale_panel")
            if verb == "create" and (not current or (current.closed and current.saved_id)):
                action = self._action(
                    "alarm",
                    "m5c-" + uuid4().hex,
                    title="M5C 对账提醒",
                    once=False,
                    schedule={
                        "zone": "Asia/Shanghai",
                        "due": int(self.book.clock.now().timestamp()) + self.due_seconds,
                    },
                )
            elif current and not current.closed and verb == "cancel":
                action = self._action("cancel", uuid4().hex, target=current.request_id)
            elif current and not current.closed and verb == "yield" and current.saved_id:
                return current
            else:
                raise ValueError("not_available")
            self.book.admit(ledger, session, action)
            return None

        selected = await self.book.store.transaction(change)
        if selected:
            await self.book.yield_to_phone(
                session, selected.request_id, peer, selected.revision, authorized=authorized
            )

    async def exchange(
        self, peer: str, verb: str, argument: str, authorized: Callable[[], bool]
    ) -> Result | None:
        session = self._session(peer)
        if argument == "-" and verb == "sync":
            action, stamp = "", ""
        elif verb == "saved" and re.fullmatch(STAMP, argument):
            action, stamp = "", argument
        elif verb in ("sync", "act") and re.fullmatch(STAMP + r"\.(ack|stop)", argument):
            stamp, action = argument.rsplit(".", 1)
        elif verb in ("registered", "verify") and re.fullmatch(STAMP + r"\.[0-9a-f]{32}", argument):
            stamp, action = argument.rsplit(".", 1)
        else:
            raise ValueError("invalid_m5c_request")
        key = Key(session.principal, _identity(session, argument))

        def change(ledger: Ledger) -> Result | None:
            if not authorized():
                raise PermissionError("not_paired")
            current = self._current(ledger, session)
            if not current:
                return None
            if not stamp:
                return Result(current)
            # A control receipt from an earlier instance never belongs on the new card.
            if stamp.rsplit(".", 3)[0] != current.stamp.rsplit(".", 3)[0]:
                return Result(current, "stale")
            if action and verb in ("sync", "act") and (prior := ledger.entry(key)):
                [receipt] = prior.receipts
                if (
                    prior.source.session_id != session.session_id
                    or receipt.get("action") != action
                    or receipt.get("target") != current.request_id
                ):
                    raise ValueError("bad_control")
                return Result(current, "applied", str(receipt["receipt_id"]))
            if current.stamp != stamp or (
                action and (current.closed or (action == "ack" and current.acknowledged))
            ):
                return Result(current, "stale")
            if verb == "registered":
                try:
                    self.book.register_phone(
                        ledger,
                        session,
                        current.request_id,
                        device_id=peer,
                        generation=current.generation,
                        revision=current.revision,
                        control_version=current.control_version,
                        registration_id=action,
                        authorized=authorized,
                    )
                except ValueError:
                    return Result(self._event_for(ledger, session, current), "stale")
                return Result(self._event_for(ledger, session, current))
            if action in ("ack",) and current.phase in (
                "yielded",
                "phone_active",
                "phone_verified",
            ):
                return Result(current, "stale")
            if verb == "verify":
                try:
                    self.book.verify_phone(
                        ledger,
                        session,
                        current.request_id,
                        generation=current.generation,
                        revision=current.revision,
                        control_version=current.control_version,
                        registration_id=action,
                        authorized=authorized,
                    )
                except ValueError:
                    return Result(self._event_for(ledger, session, current), "stale")
                return Result(self._event_for(ledger, session, current))
            if verb == "sync":
                return Result(current, "pending")
            if not authorized():
                raise PermissionError("not_paired")
            if verb == "saved":
                if current.saved_id:
                    return Result(current)
                now = self.book.clock.now()
                proof = _receipt(key.request_id, "phone_saved", now)
                proof.update(stamp=stamp)
                ledger.remember(
                    session,
                    Command(
                        "phone_saved", key.request_id, current.request_id, now, key.request_id[4:]
                    ),
                    now,
                )
                ledger.save_receipts(key, (proof,))
                return Result(self._event_for(ledger, session, current))
            receipt = self.book.admit(
                ledger,
                session,
                self._action(
                    action, key.request_id, target=current.request_id, revision=current.revision
                ),
            )
            return Result(
                self._event_for(ledger, session, current), "applied", str(receipt["receipt_id"])
            )

        return await self.book.store.transaction(change)

    def _event_for(self, ledger: Ledger, session: Session, current: Event) -> Event:
        task = ledger.reminder(Key(session.principal, current.request_id))
        if not task:
            raise ValueError("missing_reminder")
        return self._event(ledger, session, task)
