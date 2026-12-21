"""Serialize request admission, scoped controls and the final local handoff."""

from collections.abc import Callable
from datetime import datetime
from uuid import uuid4

from hestia_core.application.ports import Clock, Ledger, Receiver, Store
from hestia_core.domain.control import (
    Block,
    Command,
    Delivery,
    Intent,
    Key,
    Message,
    Reply,
    Session,
    timestamp,
)


class RequestConflict(ValueError):
    def __init__(self, key: Key) -> None:
        super().__init__("request_conflict")
        self.error: Message = {
            "protocol_version": 1,
            "request_id": key.request_id,
            "kind": "error",
            "code": "request_conflict",
            "next_step": "query_status",
            "reconcile": True,
        }


def _receipt(request_id: str, kind: str, now: datetime) -> Message:
    return {
        "protocol_version": 1,
        "request_id": request_id,
        "kind": kind,
        "received_at": timestamp(now),
        "receipt_id": uuid4().hex,
    }


def _effect(delivery: Delivery, now: datetime, completed: datetime | None = None) -> Message:
    return {
        **_receipt(delivery.key.request_id, "effect_receipt", now),
        "occurred_at": timestamp(completed or now),
        "instance_id": delivery.instance_id,
        "operation_id": delivery.operation_id,
        "attempt_id": delivery.attempt_id,
        "effect_status": "completed" if completed else "effect_unknown",
    }


def _create(ledger: Ledger, key: Key, command: Command, now: datetime) -> tuple[Message, ...]:
    blocks = ledger.blocks(key)
    receipts: list[Message] = []
    for name in command.intents:
        match = next((block for block in reversed(blocks) if block.covers(name)), None)
        if match:
            ledger.add(key, Intent(name, "blocked", match.epoch, None, None, None))
            continue
        task_id = uuid4().hex
        ledger.add(key, Intent(name, "pending", 1, task_id, uuid4().hex, uuid4().hex))
        receipts.append(
            {
                **_receipt(key.request_id, "acceptance_receipt", now),
                "task_id": task_id,
                "intent_id": name,
                "task_revision": 1,
                "control_epoch": 1,
                "acceptance_status": "accepted",
            }
        )
    return tuple(receipts)


def _cancel(ledger: Ledger, target: Key, command: Command, now: datetime) -> Message:
    previous = ledger.blocks(target)
    block = Block(previous[-1].epoch + 1 if previous else 2, command.selected)
    ledger.restrict(target, command.request_id, block)
    receipt = _receipt(command.request_id, "control_receipt", now)
    receipt.update(
        target_request_id=target.request_id,
        scope="all_intents",
        control_version=1,
        control_epoch=block.epoch,
        control_status="block_recorded",
    )
    if block.selected is not None:
        receipt.update(scope="one_intent", intent_id=block.selected)
    return receipt


def _authorize(ledger: Ledger, session: Session, now: datetime, *, control: bool = False) -> None:
    session.require_active(now, control=control)
    if ledger.is_revoked(session):
        raise PermissionError("session_revoked")


class Core:
    def __init__(
        self, store: Store, decode: Callable[[bytes], Command], clock: Clock, receiver: Receiver
    ) -> None:
        self._store = store
        self._decode = decode
        self._clock = clock
        self._receiver = receiver

    async def verify_session(self, session: Session) -> None:
        # A successful handshake does not replace the authorization inside admit.
        await self._store.transaction(lambda ledger: _authorize(ledger, session, self._clock.now()))

    async def handle(self, session: Session, payload: bytes) -> Reply:
        command = self._decode(payload)
        key = Key(session.principal, command.request_id)
        target = Key(session.principal, command.target)

        def admit(ledger: Ledger) -> Reply:
            now = self._clock.now()
            _authorize(ledger, session, now, control=command.kind == "cancel_request")
            original = ledger.entry(key)
            receipts: tuple[Message, ...] = ()
            if original:
                if original.digest != command.digest:
                    raise RequestConflict(key)
                receipts = original.receipts
            else:
                ledger.remember(session, command, now)
                if command.kind == "create_request":
                    receipts = _create(ledger, key, command, now)
                elif command.kind == "cancel_request":
                    receipts = (_cancel(ledger, target, command, now),)
                elif command.kind != "query_status":
                    raise ValueError("unknown_command")
                ledger.save_receipts(key, receipts)

            if command.kind == "query_status":
                source = ledger.entry(target)
                receipts = source.receipts if source else ()
            return Reply(receipts, ledger.snapshot(target), ledger.blocks(target))

        return await self._store.transaction(admit)

    async def revoke(self, session: Session) -> None:
        """Trusted local control, not a command supplied by a client."""
        await self._store.transaction(lambda ledger: ledger.revoke(session))

    async def handoff(self, session: Session, request_id: str, intent_id: str) -> Delivery | None:
        key = Key(session.principal, request_id)

        def claim(ledger: Ledger) -> tuple[Delivery, Session] | None:
            now = self._clock.now()
            _authorize(ledger, session, now)
            original = ledger.entry(key)
            if not original or any(b.covers(intent_id) for b in ledger.blocks(key)):
                return None
            intent = next((i for i in ledger.snapshot(key) if i.intent_id == intent_id), None)
            if not intent or intent.state != "pending":
                return None
            _authorize(ledger, original.source, now)
            if not intent.operation_id or not intent.instance_id:
                raise RuntimeError("invalid_pending_intent")
            delivery = Delivery(
                key, intent_id, intent.instance_id, intent.operation_id, uuid4().hex
            )
            # Even if the process exits immediately after COMMIT, never retry blindly.
            ledger.reserve(delivery, _effect(delivery, now))
            return delivery, original.source

        def transfer(result: tuple[Delivery, Session] | None) -> None:
            if result:
                delivery, source = result
                now = self._clock.now()
                session.require_active(now)
                source.require_active(now)
                self._receiver.accept(delivery)

        result = await self._store.transaction(claim, transfer)
        return result[0] if result else None

    async def reconcile(self, delivery: Delivery) -> bool:
        """Only the original receiver can attest to an existing attempt, even after cancellation."""
        completed = self._receiver.confirmed_at(delivery)
        if completed is None:
            return False

        def settle(ledger: Ledger) -> bool:
            for intent in ledger.snapshot(delivery.key):
                if intent.delivery == delivery and intent.effect:
                    if intent.effect["effect_status"] == "effect_unknown":
                        ledger.complete(delivery, _effect(delivery, self._clock.now(), completed))
                    return True
            return False

        return await self._store.transaction(settle)
