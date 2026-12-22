"""Single recipient. No SDK, redirects, ambient proxy, auxiliary calls or retries."""

import asyncio
import json
import re
import ssl

import h11

from hestia_core.adapters.contracts import _invalid_number, _unique_fields
from hestia_core.application.conversation import Gate
from hestia_core.domain.control import Message
from hestia_core.domain.conversation import MODEL, OUTPUT_LIMIT, Prompt, Response, Usage
from hestia_core.domain.speech import claims_effect

HOST = "api.deepseek.com"


def meter(raw: object) -> Usage | None:
    if not isinstance(raw, dict):
        return None
    try:
        cached = raw.get("prompt_tokens_details", {}).get("cached_tokens")
        hit = raw.get("prompt_cache_hit_tokens", cached)
        usage = Usage(
            raw["prompt_tokens"],
            raw["completion_tokens"],
            hit,
            raw.get("completion_tokens_details", {}).get("reasoning_tokens"),
        )
        total = raw.get("total_tokens", usage.total)
        if type(total) is not int or total != usage.total or (cached is not None and cached != hit):
            return None
        if "prompt_cache_miss_tokens" in raw:
            miss = raw["prompt_cache_miss_tokens"]
            if type(miss) is not int or hit is None or miss + hit != usage.prompt:
                return None
        return usage
    except AttributeError, KeyError, ValueError, TypeError:
        return None


def parse(raw: bytes, status: int) -> Response:
    try:
        decoded: object = json.loads(
            raw.decode(), object_pairs_hook=_unique_fields, parse_constant=_invalid_number
        )
    except ValueError, RecursionError:
        decoded = None
    obj: Message = decoded if isinstance(decoded, dict) else {}
    usage = meter(obj.get("usage"))
    if status != 200:
        return Response(
            usage=usage,
            error={401: "credentials", 402: "balance", 403: "credentials", 429: "limited"}.get(
                status, "provider"
            ),
        )
    if obj.get("model") != MODEL:
        return Response(usage=usage, error="model_mismatch")
    try:
        choices = obj["choices"]
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError
        choice = choices[0]
        message = choice["message"]
        if not isinstance(message, dict):
            raise ValueError
        text = message["content"]
        if choice["finish_reason"] == "length":
            return Response(usage=usage, error="truncated")
        if (
            choice["finish_reason"] != "stop"
            or message["role"] != "assistant"
            or message.get("tool_calls")
            or not isinstance(text, str)
            or not 0 < len(text.strip()) <= 3000
        ):
            raise ValueError
        text.encode("utf-8")
        if claims_effect(text):
            return Response(usage=usage, error="unconfirmed")
        return Response(text.strip(), usage)
    except KeyError, ValueError, IndexError, TypeError, AttributeError:
        return Response(usage=usage, error="invalid_response")


def payload(prompt: Prompt) -> bytes:
    prompt.reserve()
    body: Message = {
        "model": MODEL,
        "messages": prompt.messages(),
        "stream": False,
        "thinking": {"type": "disabled"},
        "max_tokens": OUTPUT_LIMIT,
        "temperature": 0,
    }
    return json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()


async def receive(reader: asyncio.StreamReader, wire: h11.Connection) -> Response:
    status = 0
    body = bytearray()
    size = 0
    while True:
        event = wire.next_event()
        if event is h11.NEED_DATA:
            chunk = await reader.read(16384)
            size += len(chunk)
            if size > 256 * 1024:
                return Response(error="invalid_response")
            wire.receive_data(chunk)
        elif isinstance(event, h11.Response):
            status = event.status_code
        elif isinstance(event, h11.Data):
            body.extend(event.data)
        elif isinstance(event, h11.EndOfMessage):
            return parse(bytes(body), status)
        elif not isinstance(event, h11.InformationalResponse):
            return Response(error="invalid_response")


class DeepSeek:
    def __init__(self, token: str) -> None:
        if not re.fullmatch(r"sk-[A-Za-z0-9_-]{12,192}", token):
            raise ValueError("invalid_credential")
        self._token = token

    def __eq__(self, other: object) -> bool:
        return isinstance(other, DeepSeek) and self._token == other._token

    async def complete(self, prompt: Prompt, issue: Gate) -> Response:
        data = payload(prompt)
        # Explicit CA defaults avoid TLS debug logging via SSLKEYLOGFILE.
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        await asyncio.to_thread(context.load_default_certs)
        reader, writer = await asyncio.open_connection(HOST, 443, ssl=context, server_hostname=HOST)
        try:
            wire = h11.Connection(h11.CLIENT)
            headers = [
                ("Host", HOST),
                ("Authorization", "Bearer " + self._token),
                ("Content-Type", "application/json"),
                ("Content-Length", str(len(data))),
                ("Connection", "close"),
            ]
            packet = b"".join(
                wire.send(event) or b""
                for event in (
                    h11.Request(method="POST", target="/chat/completions", headers=headers),
                    h11.Data(data=data),
                    h11.EndOfMessage(),
                )
            )
            if not await issue(lambda: writer.write(packet)):
                return Response(error="revoked")
            await writer.drain()
            return await receive(reader, wire)
        except h11.ProtocolError:
            return Response(error="invalid_response")
        finally:
            writer.close()
