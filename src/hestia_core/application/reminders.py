"""Local structured admission, durable calendar and the last pre-submit gate."""

import asyncio
from collections.abc import Callable
from dataclasses import asdict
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
            now = int(self.clock.now().timestamp())
            for task in ledger.tasks(self.principal, offset):
                key = Key(self.principal, task.target)
                tasks.append(
                    {
                        **asdict(task),
                        "wake": task.wake,
                        "elapsed": bool(task.schedule and (task.expired or now >= task.end)),
                        "notices": [asdict(n) for n in ledger.notices(key)],
                    }
                )
            return {"tasks": tasks, "held": ledger.held(), "isolated": self.store.quarantined}

        return await self.store.transaction(read)

    async def tick(self) -> float:
        """Select just one current stage under the writer. Stale wakes have no authority."""

        type Claim = tuple[float, Notice | None, int]

        def claim(ledger: Ledger) -> Claim:
            if self.closing or self.store.quarantined or ledger.held():
                return 30, None, 0
            task = ledger.soonest(self.principal)
            if not task or task.wake is None:
                return 30, None, 0
            now = self.clock.now().timestamp()
            if task.wake > now:
                return min(task.wake - now, 30), None, 0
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

    async def run(self) -> None:
        while not self.closing:
            self.changed.clear()
            delay = await self.tick()
            if delay <= 0:
                await asyncio.sleep(0)
                continue
            try:
                async with asyncio.timeout(delay):
                    await self.changed.wait()
            except TimeoutError:
                pass
