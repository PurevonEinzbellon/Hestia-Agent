"""Real framing + temporary M1 profile. Replace only the macOS peer/notification APIs."""

import asyncio
import json
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest

from hestia_core.adapters.contracts import decode_object
from hestia_core.adapters.ipc import frame, read_frame
from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.bootstrap import local_contract, open_book
from hestia_core.domain.control import Message
from tests.support.fixtures import FakeClock
from tests.support.promises import T

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def connection(
    api: LocalEndpoint,
) -> AsyncGenerator[tuple[asyncio.StreamReader, asyncio.StreamWriter]]:
    host, peer = socket.socketpair()
    # A full, bounded memory page exceeds Darwin's small socketpair buffer.
    # Keep the offline sendmsg guard in place even for local integration tests.
    host.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
    server = asyncio.create_task(api.serve(*await asyncio.open_unix_connection(sock=host)))
    reader, writer = await asyncio.open_unix_connection(sock=peer)
    try:
        yield reader, writer
    finally:
        writer.close()
        await writer.wait_closed()
        await server


async def call(api: LocalEndpoint, data: Message, *, lose: bool = False) -> Message:
    async with connection(api) as (reader, writer):
        challenge = await read_frame(reader)
        writer.write(frame(challenge) + frame(json.dumps({"protocol_version": 1, **data}).encode()))
        await writer.drain()
        if lose:
            return {}
        return decode_object(await read_frame(reader))


async def test_peer_and_nonce_rejection(tmp_path: Path) -> None:
    mac = Mock(spec=Mac)
    mac.verify.return_value = False
    async with open_book(tmp_path, clock=FakeClock(), submit=mac.submit) as book:
        api = LocalEndpoint(book, mac, local_contract(), tmp_path / "stopped", "manual")
        async with connection(api) as (r, _):
            assert await r.read() == b""
        mac.verify.return_value = True
        async with connection(api) as (r, _):
            stale = await read_frame(r)
        async with connection(api) as (r, w):
            assert await read_frame(r) != stale
            w.write(frame(stale))
            assert await r.read() == b""
        assert not mac.submit.called
        api.busy = 32
        async with connection(api) as (r, _):
            assert await r.read() == b""


async def test_reconnect_control_and_drain(tmp_path: Path) -> None:
    mac = Mock(spec=Mac)
    mac.verify.return_value = True
    mac.authorization.return_value = 1
    mac.session = 12
    marker = tmp_path / "stopped"
    async with open_book(tmp_path, clock=FakeClock(), submit=mac.submit) as book:
        api = LocalEndpoint(book, mac, local_contract(), marker, "manual")
        cmd: Message = dict(kind="memo", title="SYNTHETIC-BODY", occurred_at=T, request_id="test")
        invalid: list[Message] = [
            cmd | dict(principal="x"),
            cmd | dict(protocol_version=2),
            dict(kind="snapshot", offset=True),
            dict(kind="shutdown", extra=1),
            dict(kind="observe", result="visible"),
        ]
        for item in invalid:
            reply = await call(api, item)
            assert not reply["ok"] and "SYNTHETIC" not in str(reply)
        await call(api, cmd, lose=True)
        one = await call(api, cmd)
        assert one == await call(api, cmd)
        assert one["ok"] and "SYNTHETIC" not in str(one)
        assert (await call(api, cmd | dict(title="conflict")))["code"] == "request_conflict"
        snapshot = await call(api, dict(kind="snapshot", offset=0))
        assert snapshot["ok"] and snapshot["permission"] == 1
        assert isinstance(snapshot["tasks"], list) and len(snapshot["tasks"]) == 1
        assert (await call(api, dict(kind="shutdown")))["drained"]
        assert marker.read_text() == "12" and api.finished.is_set()
        assert not mac.submit.called
