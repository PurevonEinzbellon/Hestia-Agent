"""G09: byte-level refusals through the real stream adapter and writer."""

import asyncio
import socket
from dataclasses import replace
from pathlib import Path

import pytest

from hestia_core.adapters.ipc import MAX_FRAME, Endpoint, FrameError, frame, read_frame
from hestia_core.bootstrap import open_core
from tests.support.fixtures import (
    ACTOR,
    CANCEL,
    CREATE,
    QUERY,
    START,
    VALID,
    FakeClock,
    FakeReceiver,
    wire,
)
from tests.support.ipc import exchange

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    ("raw", "code"),
    [
        (b"", "truncated_frame"),
        (b"\0\0\0", "truncated_frame"),
        (b"\0" * 4, "invalid_length"),
        ((MAX_FRAME + 1).to_bytes(4, "big"), "invalid_length"),
        (b"\xff" * 4, "invalid_length"),
        (frame(CANCEL)[:-1], "truncated_frame"),
        (frame(b"\xff"), "invalid_json"),
        (frame(b"{}{}"), "invalid_json"),
        (frame(CANCEL.replace(b"{", b'{"sc\\u006fpe":"all_intents",')), "duplicate_key"),
        (frame(wire(VALID["cancel"], protocol_version=0)), "invalid_contract"),
        (frame(wire(VALID["cancel"], protocol_version=2)), "invalid_contract"),
        (frame(wire(VALID["cancel"], control_version=2)), "invalid_contract"),
        (frame(wire(VALID["cancel"], owner_id="actor-a")), "invalid_contract"),
        (frame(wire(VALID["completed"])), "not_a_command"),
    ],
    ids=lambda value: "input" if isinstance(value, bytes) else value,
)
async def test_refuse_before_control(tmp_path: Path, raw: bytes, code: str) -> None:
    sink = FakeReceiver()
    async with open_core(tmp_path, clock=FakeClock(), receiver=sink) as core:
        endpoint = Endpoint(core)
        assert await exchange(endpoint, raw) == {
            "kind": "rejected",
            "protocol_version": 1,
            "code": code,
        }
        assert not (await core.handle(ACTOR, QUERY)).blocks
        assert (await exchange(endpoint, frame(CREATE)))["kind"] == "result"
        assert await core.handoff(ACTOR, "request-01", "intent-01")
        assert len(sink.received) == 1


async def test_fragmentation_and_bounds() -> None:
    payload = b"x" * MAX_FRAME
    raw = frame(payload)
    reader = asyncio.StreamReader()
    for part in (raw[:1], raw[1:10], raw[10:]):
        reader.feed_data(part)
    assert await read_frame(reader) == payload
    for size in (0, MAX_FRAME + 1):
        with pytest.raises(FrameError, match="invalid_length"):
            frame(b"x" * size)


async def test_handshake_is_not_authorization(tmp_path: Path) -> None:
    clock = FakeClock()
    sink = FakeReceiver()
    async with open_core(tmp_path, clock=clock, receiver=sink) as core:
        endpoint = Endpoint(core)
        for patch in (
            {"protocol_version": True},
            {"protocol_version": 0},
            {"generation": "old"},
            {"capabilities": ["admin"]},
            {"principal": "actor-a"},
        ):
            bad = wire(endpoint.hello(), **patch)
            assert (await exchange(endpoint, frame(CANCEL), hello=bad))[
                "code"
            ] == "incompatible_peer"
        assert (await exchange(endpoint, frame(CANCEL), hello=CANCEL))[
            "code"
        ] == "incompatible_peer"
        repeated = wire(endpoint.hello()).replace(b"{", b'{"kind":"hello",')
        assert (await exchange(endpoint, frame(CANCEL), hello=repeated))["code"] == "duplicate_key"
        revoked = replace(ACTOR, session_id="revoked")
        await core.revoke(revoked)
        for session in (
            None,
            revoked,
            replace(ACTOR, can_control=False),
            replace(ACTOR, expires_at=START),
        ):
            assert (await exchange(endpoint, frame(CANCEL), session=session))[
                "code"
            ] == "not_authorized"
        assert (await exchange(endpoint, frame(CANCEL), expire=clock))["code"] == "not_authorized"
        fresh = replace(ACTOR, session_id="new", expires_at=ACTOR.expires_at.replace(year=2027))
        assert not (await core.handle(fresh, QUERY)).blocks and not sink.received


async def test_scoped_conflict_and_early_control(tmp_path: Path) -> None:
    sink = FakeReceiver()
    async with open_core(tmp_path, clock=FakeClock(), receiver=sink) as core:
        endpoint = Endpoint(core)
        assert (await exchange(endpoint, frame(CANCEL)))["restricted"]
        blocked = await exchange(endpoint, frame(CREATE))
        assert blocked["receipts"] == [] and blocked["intents"] == [
            {"intent_id": "intent-01", "state": "blocked", "effect": None}
        ]
        assert await exchange(endpoint, frame(CREATE)) == blocked
        assert (
            await exchange(endpoint, frame(wire(VALID["create"], intent_id="b")))
            == VALID["conflict"]
        )
        assert not await core.handoff(ACTOR, "request-01", "intent-01")
        other = replace(ACTOR, principal="b")
        assert (await exchange(endpoint, frame(CREATE), session=other))["kind"] == "result"
        assert await core.handoff(other, "request-01", "intent-01")
        assert len(sink.received) == 1


async def test_expired_frame_and_wrong_transport(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("hestia_core.adapters.ipc.IO_TIMEOUT", 0)
    with pytest.raises(FrameError, match="frame_timeout"):
        await read_frame(asyncio.StreamReader())
    async with open_core(tmp_path, clock=FakeClock(), receiver=FakeReceiver()) as core:
        endpoint = Endpoint(core)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as peer:
            with pytest.raises(ValueError, match="unix_stream_required"):
                await endpoint.serve(peer, ACTOR)
            assert peer.fileno() == -1
