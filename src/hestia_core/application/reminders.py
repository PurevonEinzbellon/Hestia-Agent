"""Local structured admission, durable calendar and the last pre-submit gate."""

import asyncio
from collections.abc import Callable
from dataclasses import asdict, replace
from typing import Protocol
from uuid import uuid4

from hestia_core.application.core import RequestConflict, _authorize, _cancel, _create, _receipt
from hestia_core.application.ports import Clock, Ledger, Store
from hestia_core.domain.control import Key, Message, Session
from hestia_core.domain.reminder import Action, Notice, Reminder


class LocalStore(Store, Protocol):
    @property
    def quarantined(self) -> bool: ...


class Book:
    def __init__(
        self, store: LocalStore, clock: Clock, principal: str, submit: Callable[[Notice], None]
    ) -> None:
        self.store = store
        self.clock = clock
        self.principal = principal
        self.submit = submit
        self.changed = asyncio.Event()
        self.closing = False

    def verify(self, ledger: Ledger, session: Session, *, control: bool) -> None:
        if session.principal != self.principal or self.closing:
            raise PermissionError("not_authorized")
        _authorize(ledger, session, self.clock.now(), control=control)

    def admit(self, ledger: Ledger, session: Session, action: Action) -> Message:
        cmd = action.command
        key = Key(self.principal, cmd.request_id)
        target = Key(self.principal, cmd.target)
        kind = cmd.kind

        self.verify(ledger, session, control=kind != "create_request")
        if self.store.quarantined and kind not in ("cancel_request", "stop", "hold"):
            raise ValueError("restore_isolated")
        existing = ledger.entry(key)
        if existing:
            if existing.digest != cmd.digest:
                raise RequestConflict(key)
            return (
                existing.receipts[0]
                if existing.receipts
                else {"request_id": cmd.request_id, "kind": "blocked"}
            )
        now = self.clock.now()
        ledger.remember(session, cmd, now)
        task = ledger.reminder(target)
        receipt = _receipt(cmd.request_id, "local_receipt", now)
        if kind == "create_request":
            accepted = _create(ledger, key, cmd, now)
            if not accepted:
                # The v1 ledger intentionally counts only accepted tasks.
                ledger.save_receipts(key, ())
                return {"request_id": cmd.request_id, "kind": "blocked"}
            task = Reminder(cmd.request_id, action.title, action.schedule, action.once)
            receipt = accepted[0]
        elif kind == "cancel_request":
            receipt = _cancel(ledger, target, cmd, now)
            if task and task.status == "active":
                task = task.edit(action, now)
        elif kind in ("hold", "release"):
            ledger.hold(kind == "hold")
            receipt.update(action=kind)
        else:
            if not task:
                raise ValueError("not_found")
            task = task.edit(action, now)
            receipt.update(action=kind, target=cmd.target, revision=task.revision)
            if kind == "reschedule":
                plan = task.plan(held=ledger.held())
                receipt.update(plan=plan, wake=task.wake if plan == "scheduled" else None)
        if task:
            ledger.put(self.principal, task)
        ledger.save_receipts(key, (receipt,))
        return receipt

    async def handle(self, session: Session, action: Action) -> Message:
        def admit(ledger: Ledger) -> Message:
            return self.admit(ledger, session, action)

        try:
            return await self.store.transaction(admit)
        finally:
            self.changed.set()

    async def snapshot(self, session: Session, offset: int = 0) -> Message:
        def read(ledger: Ledger) -> Message:
            self.verify(ledger, session, control=False)
            tasks = []
            held = ledger.held()
            now = int(self.clock.now().timestamp())
            for task in ledger.tasks(self.principal, offset):
                key = Key(self.principal, task.target)
                tasks.append(
                    {
                        **asdict(task),
                        "handoff_owner": task.handoff.owner,
                        "handoff_pending": task.handoff_pending,
                        "handoff_warning": task.handoff.warning(
                            task.revision, task.control_version, now
                        ),
                        "plan": task.plan(held=held) if task.schedule else None,
                        "wake": task.wake,
                        "elapsed": bool(task.schedule and (task.expired or now >= task.end)),
                        "notices": [asdict(n) for n in ledger.notices(key)],
                    }
                )
            return {"tasks": tasks, "held": held, "isolated": self.store.quarantined}

        return await self.store.transaction(read)

    async def yield_to_phone(
        self,
        session: Session,
        target: str,
        device_id: str,
        revision: int,
        *,
        authorized: Callable[[], bool] | None = None,
    ) -> Message:
        """Persist phase 1 before a trusted transport sends any activation.

        This application method is not part of the current local IPC contract.
        The M5C development adapter binds the device identifier to an authenticated
        pairing and supplies a final, synchronous authority check for the writer.
        The device identifier alone is not proof.
        """

        def yield_task(ledger: Ledger) -> Message:
            self.verify(ledger, session, control=True)
            if self.store.quarantined:
                raise ValueError("restore_isolated")
            key = Key(self.principal, target)
            task = ledger.reminder(key)
            if not task:
                raise ValueError("not_found")
            schedule = task.schedule
            if type(revision) is not int or task.revision != revision:
                raise ValueError("stale_revision")
            now = int(self.clock.now().timestamp())
            wake = task.wake
            if (
                task.status != "active"
                or ledger.held()
                or ledger.blocks(key)
                or task.stopped
                or task.paused
                or task.expired
                or schedule is None
                or wake is None
                or wake >= task.end
                or task.end <= now
            ):
                raise ValueError("not_handoffable")
            if (
                task.handoff.phase == "yielded"
                and task.handoff.device_id == device_id
                and task.handoff.task_revision == task.revision
                and task.handoff.control_version == task.control_version
            ):
                assignment = task.handoff
                if assignment.activate_by is None or now >= assignment.activate_by:
                    raise ValueError("activation_too_late")
            else:
                assignment = task.handoff.yield_to(
                    device_id,
                    task_revision=task.revision,
                    control_version=task.control_version,
                    valid_until=task.end,
                    next_wake=wake,
                    now=now,
                    has_unknown_effect=ledger.has_unknown_notice(key),
                )
            if authorized is not None and not authorized():
                raise PermissionError("not_paired")
            updated = replace(task, handoff=assignment)
            ledger.put(self.principal, updated)
            return {
                "kind": "handoff_yielded",
                "target": target,
                "revision": updated.revision,
                "control_version": updated.control_version,
                "handoff": asdict(assignment),
            }

        return await self.store.transaction(yield_task)

    def register_phone(
        self,
        ledger: Ledger,
        session: Session,
        target: str,
        *,
        device_id: str,
        generation: int,
        revision: int,
        control_version: int,
        registration_id: str,
        authorized: Callable[[], bool],
    ) -> Message:
        """Commit phase 2 only for the paired phone's durable system receipt."""
        self.verify(ledger, session, control=True)
        if self.store.quarantined:
            raise ValueError("restore_isolated")
        task = ledger.reminder(Key(self.principal, target))
        if not task:
            raise ValueError("not_found")
        if (
            task.revision != revision
            or task.control_version != control_version
            or task.handoff.device_id != device_id
            or device_id != session.session_id.removeprefix("m5c:")
        ):
            raise ValueError("stale_handoff")
        now = int(self.clock.now().timestamp())
        assignment = task.handoff.activate(
            device_id=device_id,
            generation=generation,
            task_revision=revision,
            control_version=control_version,
            current_task_revision=task.revision,
            current_control_version=task.control_version,
            now=now,
            registration_id=registration_id,
        )
        if not authorized():
            raise PermissionError("not_paired")
        updated = replace(task, handoff=assignment)
        ledger.put(self.principal, updated)
        return {"kind": "phone_registration", "target": target, "handoff": asdict(assignment)}

    def verify_phone(
        self,
        ledger: Ledger,
        session: Session,
        target: str,
        *,
        generation: int,
        revision: int,
        control_version: int,
        registration_id: str,
        authorized: Callable[[], bool],
    ) -> Message:
        """Commit phase 3 after the same paired installation re-presents its receipt."""
        self.verify(ledger, session, control=True)
        if self.store.quarantined:
            raise ValueError("restore_isolated")
        task = ledger.reminder(Key(self.principal, target))
        if not task:
            raise ValueError("not_found")
        assignment = task.handoff.verify(
            generation=generation,
            registration_id=registration_id,
            current_task_revision=task.revision,
            current_control_version=task.control_version,
            now=int(self.clock.now().timestamp()),
        )
        if (
            task.revision != revision
            or task.control_version != control_version
            or assignment.device_id != session.session_id.removeprefix("m5c:")
            or assignment.task_revision != revision
            or assignment.control_version != control_version
            or not authorized()
        ):
            raise PermissionError("registration_mismatch")
        updated = replace(task, handoff=assignment)
        ledger.put(self.principal, updated)
        return {
            "kind": "phone_registration_verified",
            "target": target,
            "handoff": asdict(assignment),
        }

    async def tick(self, *, ready: Callable[[], bool] | None = None) -> float:
        """Select just one current stage under the writer. Stale wakes have no authority."""

        type Claim = tuple[float, Notice | None, int]

        def claim(ledger: Ledger) -> Claim:
            if self.closing or self.store.quarantined or ledger.held():
                return 30, None, 0
            task = ledger.soonest(self.principal, mac_owned=True)
            if not task or task.wake is None:
                return 30, None, 0
            now = self.clock.now().timestamp()
            if task.wake > now:
                return min(task.wake - now, 30), None, 0
            # Only a synchronous cache check here. Unknown authorization must
            # not burn a due stage, postpone expiry or block control writes.
            if now < task.end and ready is not None and not ready():
                return min(task.end - now, 1), None, 0
            key = Key(self.principal, task.target)
            if ledger.blocks(key):
                raise RuntimeError("inconsistent_control")
            updated, stage = task.advance(int(now))
            ledger.put(self.principal, updated)
            if not stage:
                return 0, None, 0
            notice = Notice(task.target, stage, uuid4().hex, uuid4().hex, task.revision, int(now))
            ledger.record(self.principal, notice)
            return 0, notice, min(task.end, updated.wake or task.end)

        expired: list[str] = []

        def transfer(result: Claim) -> None:
            # No queued control can interleave between COMMIT and this non-waiting call.
            if notice := result[1]:
                if not notice.submitted <= self.clock.now().timestamp() < result[2]:
                    expired.append(notice.operation)
                else:
                    try:
                        self.submit(notice)
                    except OSError:
                        # Loss at handoff is ambiguous. Keep this attempt unknown
                        # without taking down other due work or creating a retry.
                        return

        delay, _, _ = await self.store.transaction(claim, transfer)
        if expired:
            await self.observe(expired[0], "expired")
        return delay

    async def observe(self, operation: str, result: str) -> bool:
        # Trusted native callback only, not part of the client command vocabulary.
        if result not in ("system", "visible", "failed", "denied", "unavailable", "expired"):
            raise ValueError("unknown_evidence")
        return await self.store.transaction(
            lambda ledger: ledger.observe(
                self.principal, operation, result, int(self.clock.now().timestamp())
            )
        )

    async def drain(self, session: Session) -> None:
        def close(ledger: Ledger) -> None:
            self.verify(ledger, session, control=True)
            self.closing = True

        await self.store.transaction(close)
        self.changed.set()

    async def run(self, *, ready: Callable[[], bool] | None = None) -> None:
        while not self.closing:
            self.changed.clear()
            delay = await self.tick(ready=ready)
            if delay <= 0:
                await asyncio.sleep(0)
                continue
            try:
                async with asyncio.timeout(delay):
                    await self.changed.wait()
            except TimeoutError:
                pass
