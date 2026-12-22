"""The same frozen samples run against a controlled receiver or a selected candidate."""

import asyncio
import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

from hestia_core.application.conversation import Conversation, Gate, Model
from hestia_core.bootstrap import open_book
from hestia_core.domain.control import Message
from hestia_core.domain.conversation import Prompt, Response, Usage
from tests.support.fixtures import EXAMPLES, FakeClock
from tests.support.promises import USER, T, alarm

CASES: list[list[str]] = json.loads((EXAMPLES / "b2.json").read_bytes())


class Fake:
    def __init__(self, *results: Response) -> None:
        self.results = list(results)
        self.prompts: list[Prompt] = []
        self.before = asyncio.Event()
        self.sent = asyncio.Event()
        self.ready = asyncio.Event()
        self.ready.set()
        self.release = asyncio.Event()
        self.release.set()

    async def complete(self, prompt: Prompt, issue: Gate) -> Response:
        self.before.set()
        await self.ready.wait()
        if not await issue(lambda: self.prompts.append(prompt)):
            return Response(error="revoked")
        response = self.results.pop(0) if self.results else Response("合成答复", Usage(2, 1))
        self.sent.set()
        await self.release.wait()
        return response


def say(chat: Conversation, request: str, text: str, **args: Any) -> Message:
    data: Message = dict(
        protocol_version=1,
        kind="say",
        text=text,
        request_id=request,
        occurred_at=T,
        zone="Asia/Shanghai",
    )
    if "main" in chat.grants:
        data["grant"] = chat.grants["main"].id
    return data | args


async def view(chat: Conversation) -> dict[str, Any]:
    return cast(dict[str, Any], await chat.snapshot(USER))


async def idle(chat: Conversation) -> None:
    await asyncio.gather(*chat.jobs)
    assert not chat.worker_error


@asynccontextmanager
async def opened(
    directory: Path, model: Model | None = None, *, timeout: float = 30, seed: bool = True
) -> AsyncGenerator[Conversation]:
    async with open_book(directory, clock=FakeClock(), submit=lambda _: None) as book:
        chat = Conversation(book, timeout=timeout)
        await chat.recover()
        try:
            if seed:
                for key, title in (("A", "交材料"), ("B", "交报告")):
                    await book.handle(
                        USER,
                        alarm(
                            key,
                            title=title,
                            schedule={"zone": "Asia/Shanghai", "due": T + 86400 * 2},
                        ),
                    )
            if model:
                await chat.configure(USER, chat.epoch, "main", model)
            yield chat
        finally:
            await chat.close()


def part_label(part: object) -> str:
    """Reject malformed projections rather than counting them as successful B2 matches."""
    if not isinstance(part, dict) or "target" not in part:
        raise ValueError("invalid_part")
    kind, target = part.get("kind"), part["target"]
    if not isinstance(kind, str) or (target is not None and not isinstance(target, str)):
        raise ValueError("invalid_part")
    return kind + (":" + target if target in ("A", "B") else "")


async def sample(chat: Conversation, case: list[str]) -> str:
    _, text, link, _ = case
    kwargs: dict[str, Any] = {}
    if link == "prior":
        prior = (
            "用一个比喻解释云为什么会飘。"
            if "比喻" in text
            else "我得奖了，但其实很难受，先别开玩笑。"
        )
        await chat.submit(USER, say(chat, "p", prior))
        await idle(chat)
        kwargs["parent"] = "p"
    elif link:
        kwargs.update(target=link, revision=1)
    data = say(chat, "turn", text, **kwargs)
    first = await chat.submit(USER, data)
    assert first == await chat.submit(USER, data)
    await idle(chat)
    turn = (await view(chat))["turns"][0]
    if turn["status"] not in ("local", "answered"):
        return "failed:" + str(turn["reason"])
    return ",".join(part_label(p) for p in turn["parts"])
