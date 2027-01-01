"""M1 writer, persistent receipts and signed M5C requests. No system alarm."""

import asyncio
import ipaddress
import json
from dataclasses import asdict, replace
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from hestia_core.adapters.lan import Channel, fingerprint
from hestia_core.application.pairing import Pairing
from hestia_core.application.reconciliation import Event, Reconciliation, Result
from hestia_core.bootstrap import local_contract, open_book
from hestia_core.domain.control import Key
from tests.m5.test_m5b_pairing import request
from tests.support.fixtures import EXAMPLES, FakeClock
from tests.support.promises import USER, alarm

PEER = "b" * 64
OTHER = "e" * 64


def yes() -> bool:
    return True


async def create(sync: Reconciliation, peer: str = PEER) -> Event:
    await sync.local(peer, "create", "-", yes)
    event = await sync.current(peer)
    assert event
    return event


async def send(sync: Reconciliation, verb: str, arg: str) -> Result:
    result = await sync.exchange(PEER, verb, arg, yes)
    assert result
    return result


@pytest.mark.asyncio
async def test_real_book_reopens_and_recovers_both_receipts(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        assert not await sync.current(PEER)
        event = await create(sync)
        key = Key(book.principal, event.request_id)
        [intent] = await book.store.transaction(lambda ledger: ledger.snapshot(key))
        assert (event.task_id, event.instance_id, event.operation_id) == (
            intent.task_id,
            intent.instance_id,
            intent.operation_id,
        )
        assert not event.saved_id
        with pytest.raises(ValueError):
            await sync.local(PEER, "yield", event.stamp, yes)
        first = await send(sync, "saved", event.stamp)
        assert first.event.saved_id and first.event.phase == "mac_owned"
        assert await send(sync, "saved", event.stamp) == first
        ack = event.stamp + ".ack"
        assert (await send(sync, "sync", ack)).outcome == "pending"
        responses = await asyncio.gather(*(send(sync, "act", ack) for _ in range(5)))
        accepted = responses[0]
        assert accepted.control_id and all(r == accepted for r in responses)
        assert accepted.event == replace(
            event,
            revision=2,
            control_version=2,
            acknowledged=True,
            assigned_revision=2,
            assigned_control=2,
        )
        assert (await send(sync, "saved", event.stamp)).outcome == "stale"
    clock.wall += timedelta(seconds=50)
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as reopened:
        sync = Reconciliation(reopened, local_contract().action)
        assert await send(sync, "sync", ack) == accepted
        assert await send(sync, "act", ack) == accepted
        [task] = await reopened.store.transaction(lambda ledger: ledger.tasks(USER.principal, 0))
        assert task.acknowledged and task.status == "active" and not task.stopped and task.wake
        stopped = await send(sync, "act", accepted.event.stamp + ".stop")
        assert stopped.event.stopped and stopped.event.revision == 3
        assert (await send(sync, "sync", ack)).control_id == accepted.control_id
        assert (await send(sync, "act", stopped.event.stamp + ".ack")).outcome == "stale"
        [task] = await reopened.store.transaction(lambda ledger: ledger.tasks(USER.principal, 0))
        assert not task.candidates() and not task.wake
        with pytest.raises(ValueError):
            await sync.local(PEER, "create", stopped.event.stamp, yes)
        closed = await send(sync, "saved", stopped.event.stamp)
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as final:
        assert await Reconciliation(final, local_contract().action).current(PEER) == closed.event


@pytest.mark.asyncio
async def test_probe_due_window_can_be_shortened_without_changing_default(tmp_path: Path) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        default = await create(Reconciliation(book, local_contract().action))
        assert default.due == int(clock.now().timestamp()) + 600

    async with open_book(tmp_path / "short", clock=clock, submit=lambda _: None) as book:
        accelerated = await create(Reconciliation(book, local_contract().action, due_seconds=120))
        assert accelerated.due == int(clock.now().timestamp()) + 120
        with pytest.raises(ValueError, match="invalid_probe_due_seconds"):
            Reconciliation(book, local_contract().action, due_seconds=59)


@pytest.mark.asyncio
async def test_generation_change_and_mac_cancel_win_over_offline_action(tmp_path: Path) -> None:
    clock = FakeClock()
    notices: list[object] = []
    async with open_book(tmp_path, clock=clock, submit=notices.append) as book:
        sync = Reconciliation(book, local_contract().action)
        event = await create(sync)
        await send(sync, "saved", event.stamp)
        await sync.local(PEER, "yield", event.stamp, yes)
        yielded = (await send(sync, "sync", "-")).event
        assert yielded.phase == "yielded" and yielded.generation == 1 and not yielded.saved_id
        assert (await send(sync, "act", event.stamp + ".stop")).outcome == "stale"
        assert (await send(sync, "saved", event.stamp)).outcome == "stale"
        saved = await send(sync, "saved", yielded.stamp)
        assert saved.event.phase == "yielded" and saved.event.saved_id
        assert saved.event.activate_by == event.due + 30
        clock.wall += timedelta(seconds=631)
        await book.tick()
        assert not notices and await sync.current(PEER) == saved.event
        await sync.local(PEER, "cancel", yielded.stamp, yes)
        pending = yielded.stamp + ".ack"
        conflict = await send(sync, "sync", pending)
        assert conflict.event.cancelled and not conflict.event.saved_id
        assert conflict.event.revision == 2 and conflict.event.assigned_revision == 1
        assert conflict.outcome == "stale" and await send(sync, "act", pending) == conflict
        confirmed = await send(sync, "saved", conflict.event.stamp)
        assert confirmed.event.phase == "yielded" and confirmed.event.saved_id
        await sync.local(PEER, "create", confirmed.event.stamp, yes)
        assert (await send(sync, "act", pending)).outcome == "stale"
        assert (await send(sync, "sync", "-")).event.request_id != event.request_id


@pytest.mark.asyncio
async def test_scope_and_transaction_authority(tmp_path: Path) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        await book.handle(USER, alarm("m5c-" + "a" * 32))
        assert not await sync.current(PEER)
        event = await create(sync)
        assert not await sync.exchange(OTHER, "sync", "-", yes)
        second = await create(sync, OTHER)
        assert second != event and await sync.current(PEER) == event
        with pytest.raises(ValueError):
            await sync.local(PEER, "cancel", second.stamp, yes)
        for changed in (
            replace(event, instance_id="f" * 32),
            replace(event, operation_id="a" * 32),
            replace(event, control_version=2),
            replace(event, revision=2),
            second,
        ):
            assert (await send(sync, "saved", changed.stamp)).outcome == "stale"
            assert (await send(sync, "act", changed.stamp + ".ack")).outcome == "stale"
        with pytest.raises(PermissionError):
            await sync.exchange(PEER, "act", event.stamp + ".stop", iter([True, False]).__next__)
        assert await sync.current(PEER) == event
        await send(sync, "saved", event.stamp)
        with pytest.raises(PermissionError):
            await sync.local(PEER, "yield", event.stamp, iter([True, False]).__next__)
        assert (await send(sync, "sync", "-")).event.phase == "mac_owned"


@pytest.mark.asyncio
async def test_signed_business_is_opt_in_and_not_a_sample(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(key.public_key())
    pin, nonce = "1" * 64, "2" * 64
    pairing = Pairing(peer, lambda _: None, lambda: 0)
    channel = Channel(pairing, pin, ipaddress.IPv4Network("10.0.0.0/24"), b"probe", lambda: None)
    frame = request(key, pin, nonce, "sync")
    assert await channel.business_reply(frame, nonce) == b"disabled"
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        channel.business = sync
        assert await channel.business_reply(frame, nonce) == b"empty"
        event = await create(sync, peer)
        data = await channel.business_reply(frame, nonce)
        assert data.startswith(b"event ") and json.loads(data[6:]) == asdict(Result(event))
        for verb, arg in [
            ("act", event.stamp + ".complete"),
            ("saved", "-"),
            ("act", "-"),
            ("sync", event.stamp + ".stop.extra"),
            ("saved", event.stamp + ".ack"),
        ]:
            assert (
                await channel.business_reply(request(key, pin, nonce, verb, arg), nonce)
                == b"unavailable"
            )
        assert not channel.reads

        async def revoke_before_response(*_: object) -> Result:
            assert pairing.revoke(peer) == "revoked"
            return Result(event)

        # Even a completed database read cannot be sent after revocation.
        with patch.object(sync, "exchange", side_effect=revoke_before_response):
            assert await channel.business_reply(frame, nonce) == b"denied"
        assert await channel.business_reply(frame, nonce) == b"denied"
        assert (
            await channel.business_reply(
                request(key, pin, nonce, "act", event.stamp + ".ack"), nonce
            )
            == b"denied"
        )
        assert await sync.current(peer) == event


def test_cross_language_event_fixture() -> None:
    event = Event(
        "m5c-" + "1" * 32,
        "2" * 32,
        "3" * 32,
        "4" * 32,
        "5" * 32,
        2,
        2,
        1,
        "yielded",
        PEER,
        1,
        1,
        1800000030,
        1800000000,
        1800000060,
        True,
        False,
        False,
        None,
        None,
    )
    expected = json.dumps(asdict(Result(event, "applied", "6" * 32)), separators=(",", ":"))
    assert (EXAMPLES / "handoff/m5c.json").read_text().strip() == expected


@pytest.mark.asyncio
async def test_old_control_proof_is_not_attached_to_the_next_instance(tmp_path: Path) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        event = await create(sync)
        argument = event.stamp + ".stop"
        first = await send(sync, "act", argument)
        await send(sync, "saved", first.event.stamp)
        await sync.local(PEER, "create", first.event.stamp, yes)
        current = await send(sync, "sync", "-")
        assert current.event.instance_id != first.event.instance_id
        for verb in ("sync", "act"):
            assert await send(sync, verb, argument) == Result(current.event, "stale")


@pytest.mark.asyncio
async def test_restore_guard_forbids_reconciliation(tmp_path: Path) -> None:
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        event = await create(Reconciliation(book, local_contract().action))
    (tmp_path / "restore.head").unlink()
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as reopened:
        sync = Reconciliation(reopened, local_contract().action)
        assert reopened.store.quarantined
        for verb, arg in [("sync", "-"), ("saved", event.stamp), ("act", event.stamp + ".stop")]:
            with pytest.raises(ValueError, match="restore_isolated"):
                await send(sync, verb, arg)


@pytest.mark.asyncio
async def test_phone_registration_and_core_verification_are_separate_durable_phases(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        event = await create(sync)
        await send(sync, "saved", event.stamp)
        await sync.local(PEER, "yield", event.stamp, yes)
        yielded = await send(sync, "sync", "-")
        event = yielded.event
        assert event.phase == "yielded" and event.device_id == PEER
        registration = "c" * 32
        argument = event.stamp + "." + registration
        active = await send(sync, "registered", argument)
        assert active.event.phase == "phone_active"
        assert active.event.device_id == PEER and active.event.registration_id == registration
        assert active.event.generation == event.generation
        assert (await send(sync, "registered", argument)) == active
        assert (await send(sync, "act", active.event.stamp + ".ack")).outcome == "stale"
        verified = await send(sync, "verify", argument)
        assert verified.event.phase == "phone_verified"
        assert verified.event.registration_id == registration
        assert await send(sync, "verify", argument) == verified
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as reopened:
        assert (
            await Reconciliation(reopened, local_contract().action).current(PEER) == verified.event
        )


@pytest.mark.asyncio
async def test_registration_rejects_wrong_device_revision_and_expired_window(
    tmp_path: Path,
) -> None:
    clock = FakeClock()
    async with open_book(tmp_path, clock=clock, submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        event = await create(sync)
        await send(sync, "saved", event.stamp)
        await sync.local(PEER, "yield", event.stamp, yes)
        event = (await send(sync, "sync", "-")).event
        bad = await sync.exchange(OTHER, "registered", event.stamp + "." + "d" * 32, yes)
        assert bad is None
        assert event.activate_by is not None
        clock.wall += timedelta(seconds=event.activate_by - int(clock.wall.timestamp()))
        late = await send(sync, "registered", event.stamp + "." + "d" * 32)
        assert late.outcome == "stale" and late.event.phase == "yielded"


@pytest.mark.asyncio
async def test_signed_registration_and_verification_are_bound_to_phone_key(tmp_path: Path) -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    peer = fingerprint(key.public_key())
    pin, nonce = "1" * 64, "2" * 64
    pairing = Pairing(peer, lambda _: None, lambda: 0)
    channel = Channel(pairing, pin, ipaddress.IPv4Network("10.0.0.0/24"), b"probe", lambda: None)
    async with open_book(tmp_path, clock=FakeClock(), submit=lambda _: None) as book:
        sync = Reconciliation(book, local_contract().action)
        channel.business = sync
        event = await create(sync, peer)
        await sync.exchange(peer, "saved", event.stamp, yes)
        await sync.local(peer, "yield", event.stamp, yes)
        yielded = await sync.current(peer)
        assert yielded and yielded.phase == "yielded"
        await sync.exchange(peer, "saved", yielded.stamp, yes)
        yielded = await sync.current(peer)
        assert yielded and yielded.saved_id
        registration = "c" * 32
        argument = yielded.stamp + "." + registration

        registered = await channel.business_reply(
            request(key, pin, nonce, "registered", argument), nonce
        )
        assert registered.startswith(b"event ")
        raw_active = json.loads(registered[6:])
        active = Result(
            Event(**raw_active["event"]), raw_active["outcome"], raw_active["control_id"]
        )
        assert active.event.phase == "phone_active"
        assert active.event.registration_id == registration and active.event.device_id == peer
        verified = await channel.business_reply(request(key, pin, nonce, "verify", argument), nonce)
        assert verified.startswith(b"event ")
        raw_complete = json.loads(verified[6:])
        complete = Result(
            Event(**raw_complete["event"]), raw_complete["outcome"], raw_complete["control_id"]
        )
        assert complete.event.phase == "phone_verified"
        assert complete.event.generation == yielded.generation
        stale = await sync.exchange(peer, "act", yielded.stamp + ".ack", yes)
        assert stale and stale.outcome == "stale"
