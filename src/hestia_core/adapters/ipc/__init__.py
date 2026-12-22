"""Single-command v1 probe over pre-bound, private Unix streams. No listener."""

import asyncio
import json
import socket
from contextlib import suppress
from uuid import uuid4

from hestia_core.adapters.contracts import ContractError, decode_object
from hestia_core.application.core import Core, RequestConflict
from hestia_core.domain.control import Message, Session

MAX_FRAME = 1 << 20
IO_TIMEOUT = 5.0


class FrameError(ValueError):
    pass


def frame(payload: bytes) -> bytes:
    if not 0 < len(payload) <= MAX_FRAME:
        raise FrameError("invalid_length")
    return len(payload).to_bytes(4, "big") + payload


async def read_frame(reader: asyncio.StreamReader) -> bytes:
    try:
        async with asyncio.timeout(IO_TIMEOUT):
            size = int.from_bytes(await reader.readexactly(4), "big")
            if not 0 < size <= MAX_FRAME:
                raise FrameError("invalid_length")
            return await reader.readexactly(size)
    except asyncio.IncompleteReadError:
        raise FrameError("truncated_frame") from None
    except TimeoutError:
        raise FrameError("frame_timeout") from None


async def _send(writer: asyncio.StreamWriter, message: Message) -> None:
    writer.write(frame(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode()))
    async with asyncio.timeout(IO_TIMEOUT):
        await writer.drain()


class Endpoint:
    """Identity is supplied out of band by the owner of the socket pair, not by hello."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.generation = uuid4().hex

    def hello(self) -> Message:
        return {
            "kind": "hello",
            "protocol_version": 1,
            "generation": self.generation,
            "capabilities": ["request_v1"],
        }

    async def _exchange(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, session: Session | None
    ) -> Message:
        hello = decode_object(await read_frame(reader))
        if type(hello.get("protocol_version")) is not int or hello != self.hello():
            raise FrameError("incompatible_peer")
        if session is None:
            raise PermissionError
        await self.core.verify_session(session)
        await _send(writer, {**hello, "kind": "ready"})
        reply = await self.core.handle(session, await read_frame(reader))
        return {
            "kind": "result",
            "protocol_version": 1,
            "receipts": reply.receipts,
            "intents": [
                {"intent_id": item.intent_id, "state": item.state, "effect": item.effect}
                for item in reply.intents
            ],
            "restricted": bool(reply.blocks),
        }

    async def serve(self, peer: socket.socket, session: Session | None) -> None:
        if peer.family != socket.AF_UNIX or peer.type != socket.SOCK_STREAM:
            peer.close()
            raise ValueError("unix_stream_required")
        reader, writer = await asyncio.open_unix_connection(sock=peer)
        try:
            try:
                response: Message = await self._exchange(reader, writer, session)
            except RequestConflict as exc:
                response = exc.error
            except (FrameError, ContractError) as exc:
                response = {"kind": "rejected", "protocol_version": 1, "code": str(exc)}
            except PermissionError:
                response = {"kind": "rejected", "protocol_version": 1, "code": "not_authorized"}
            await _send(writer, response)
        except ConnectionError, TimeoutError:
            # A lost reply is not evidence of rollback. Retry with the same identity.
            return
        finally:
            writer.close()
            with suppress(ConnectionError):
                await writer.wait_closed()
