"""Drive one private Unix socket pair with a trusted, out-of-band test session."""

import asyncio
import socket

from hestia_core.adapters.contracts import decode_object
from hestia_core.adapters.ipc import Endpoint, frame, read_frame
from hestia_core.domain.control import Message, Session
from tests.support.fixtures import ACTOR, FakeClock, wire


async def exchange(
    endpoint: Endpoint,
    command: bytes,
    *,
    hello: bytes | None = None,
    session: Session | None = ACTOR,
    expire: FakeClock | None = None,
) -> Message:
    host, client = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
    async with asyncio.TaskGroup() as group:
        group.create_task(endpoint.serve(host, session))
        reader, writer = await asyncio.open_unix_connection(sock=client)
        try:
            writer.write(frame(wire(endpoint.hello()) if hello is None else hello))
            first = decode_object(await read_frame(reader))
            if first["kind"] == "rejected":
                return first
            assert first == {**endpoint.hello(), "kind": "ready"}
            if expire:
                expire.advance_wall(3600)
            writer.write(command)
            await writer.drain()
            writer.write_eof()
            response = decode_object(await read_frame(reader))
            assert await reader.read() == b""
            return response
        finally:
            writer.close()
            await writer.wait_closed()
