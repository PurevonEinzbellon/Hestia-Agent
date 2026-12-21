"""G06: exercise the real byte entry, scoped controls and independent effect evidence."""

import asyncio
import json
from dataclasses import replace
from datetime import timedelta
from pathlib import Path

import pytest

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.application.core import RequestConflict
from hestia_core.bootstrap import open_core
from tests.support.fixtures import (
    ACTOR,
    CANCEL,
    CREATE,
    EXAMPLES,
    QUERY,
    SCOPED,
    START,
    VALID,
    FakeClock,
    FakeReceiver,
    wire,
)

pytestmark = pytest.mark.asyncio
CONTRACT = Contract(EXAMPLES.parents[1] / "v1/message.schema.json")


@pytest.mark.parametrize("early", [True, False])
async def test_partial_cancel_survives_reopen(tmp_path: Path, early: bool) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    create, cancel = wire(SCOPED["create"]), wire(SCOPED["cancel"])
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        if not early:
            initial = await core.handle(ACTOR, create)
            assert len(initial.receipts) == 2
        stop = await core.handle(ACTOR, cancel)
        (receipt,) = stop.receipts
        assert CONTRACT.decode(wire(receipt))["intent_id"] == "intent-01"
        assert receipt["scope"] == "one_intent"
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        reply = await core.handle(ACTOR, create)
        first, second = reply.intents
        assert first.state == ("blocked" if early else "cancelled")
        assert (first.control_epoch, second.control_epoch) == (2, 1)
        assert (first.operation_id is None) == early
        assert second.state == "pending"
        assert len(reply.receipts) == (1 if early else 2)
        assert (await core.handle(ACTOR, cancel)).receipts == stop.receipts
        assert await core.handoff(ACTOR, "request-01", "intent-01") is None
        sent = await core.handoff(ACTOR, "request-01", "intent-02")
        assert sent and receiver.received == [sent]
        assert sent.operation_id == second.operation_id
        final = await core.handle(ACTOR, wire(VALID["cancel"], request_id="cancel-all"))
        assert all(i.control_epoch == 3 for i in final.intents)
        assert final.intents[1].state == "submitted"
        assert final.intents[1].delivery == sent


async def test_subject_isolation_and_payload_conflict(tmp_path: Path) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    other = replace(ACTOR, principal="actor-b")
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        await core.handle(ACTOR, CANCEL)
        assert not (await core.handle(other, QUERY)).blocks
        assert (await core.handle(ACTOR, CREATE)).intents[0].state == "blocked"
        accepted = await core.handle(other, CREATE)
        assert accepted.intents[0].state == "pending"
        assert CONTRACT.decode(wire(accepted.receipts[0]))["acceptance_status"] == "accepted"
        await core.revoke(ACTOR)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        for changed in (
            wire(VALID["create"], intent_id="different"),
            wire(VALID["cancel"], request_id="request-01", target_request_id="different"),
        ):
            with pytest.raises(RequestConflict) as failure:
                await core.handle(other, changed)
            assert CONTRACT.decode(wire(failure.value.error)) == VALID["conflict"]
        reordered = json.dumps(VALID["create"], sort_keys=True, indent=2).encode()
        assert await core.handle(other, reordered) == accepted
        sent = await core.handoff(other, "request-01", "intent-01")
        assert sent and receiver.received == [sent]
        assert (await core.handle(other, CANCEL)).intents[0].delivery == sent
        with pytest.raises(RequestConflict):
            await core.handle(other, wire(SCOPED["cancel"]))
        assert (await core.handle(other, QUERY)).blocks[0].selected is None


async def test_invalid_and_unauthorized_control_does_not_reserve_id(tmp_path: Path) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        for raw in (
            wire(VALID["cancel"], protocol_version=0),
            wire(VALID["cancel"], owner_id="actor-a"),
            CANCEL.replace(b"{", b'{"scope":"all_intents",'),
            wire(VALID["completed"]),
        ):
            with pytest.raises(ContractError):
                await core.handle(ACTOR, raw)
        for denied in (replace(ACTOR, can_control=False), replace(ACTOR, expires_at=START)):
            with pytest.raises(PermissionError):
                await core.handle(denied, CANCEL)
        assert not (await core.handle(ACTOR, QUERY)).blocks
        assert (await core.handle(ACTOR, CREATE)).intents[0].state == "pending"
        assert (await core.handle(ACTOR, CANCEL)).intents[0].state == "cancelled"
        assert not receiver.received


@pytest.mark.parametrize("revoked", [False, True])
async def test_recheck_original_grant_before_transfer(tmp_path: Path, revoked: bool) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    fresh = replace(ACTOR, session_id="fresh", expires_at=START + timedelta(days=2))
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        initial = await core.handle(ACTOR, CREATE)
        clock.advance_wait(7200)
        assert clock.now() == START and clock.monotonic() == 7200
        if revoked:
            await core.revoke(ACTOR)
        else:
            clock.advance_wall(3600)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        with pytest.raises(PermissionError):
            await core.handle(ACTOR, CREATE)
        assert await core.handle(fresh, CREATE) == initial
        with pytest.raises(PermissionError):
            await core.handoff(fresh, "request-01", "intent-01")
        assert not receiver.received
        await core.handle(fresh, wire(VALID["create"], request_id="independent"))
        assert await core.handoff(fresh, "independent", "intent-01")


async def test_concurrent_duplicate_admission_and_claim(tmp_path: Path) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        created = await asyncio.gather(*(core.handle(ACTOR, CREATE) for _ in range(12)))
        assert all(reply == created[0] for reply in created)
        results = await asyncio.gather(
            *(core.handoff(ACTOR, "request-01", "intent-01") for _ in range(12))
        )
        assert [r for r in results if r] == receiver.received
        assert len(receiver.received) == 1


async def test_late_receipt_after_cancel_and_revocation(tmp_path: Path) -> None:
    clock, receiver = FakeClock(), FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        accepted = await core.handle(ACTOR, CREATE)
        sent = await core.handoff(ACTOR, "request-01", "intent-01")
        assert sent
        cancelled = await core.handle(ACTOR, CANCEL)
        assert not await core.reconcile(sent)
        retry = await core.handle(ACTOR, CREATE)
        assert retry.receipts == accepted.receipts and retry.intents == cancelled.intents
        unknown = retry.intents[0].effect
        assert unknown and CONTRACT.decode(wire(unknown))["effect_status"] == "effect_unknown"
        await core.revoke(ACTOR)
    async with open_core(tmp_path, clock=clock, receiver=receiver) as core:
        fresh = replace(ACTOR, session_id="fresh")
        snapshot = await core.handle(fresh, QUERY)
        assert snapshot.intents == retry.intents
        assert await core.handoff(fresh, "request-01", "intent-01") is None
        receiver.confirm(sent, START)
        clock.advance_wall(120)
        assert await core.reconcile(sent)
        after = await core.handle(fresh, QUERY)
        completed = after.intents[0].effect
        assert completed and CONTRACT.decode(wire(completed))["effect_status"] == "completed"
        assert completed["occurred_at"] != completed["received_at"]
        assert completed["attempt_id"] == unknown["attempt_id"]
        assert completed["receipt_id"] != unknown["receipt_id"]
        assert after.blocks == snapshot.blocks and after.intents[0].state == "submitted"
        assert await core.reconcile(sent)
        assert await core.handle(fresh, QUERY) == after
        assert receiver.received == [sent]
