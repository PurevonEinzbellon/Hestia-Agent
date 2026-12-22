"""Manual, metered probe. No automatic execution or provider substitution."""

import asyncio
import hashlib
import sys
import tempfile
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from hestia_core.adapters.deepseek import DeepSeek
from hestia_core.application.conversation import Gate
from hestia_core.domain.conversation import Prompt, Response
from tests.support.b2 import CASES, idle, opened, sample, say, view
from tests.support.fixtures import EXAMPLES
from tests.support.promises import USER, T


class Observed:
    def __init__(self, client: DeepSeek) -> None:
        self.client = client
        self.calls = self.prompt = self.output = self.cached = self.metered = 0
        self.sent = asyncio.Event()
        self.release = asyncio.Event()
        self.release.set()
        self.fault = False

    async def complete(self, prompt: Prompt, issue: Gate) -> Response:
        async def dispatch(write: Callable[[], None]) -> bool:
            ok = await issue(write)
            if ok:
                self.calls += 1
                self.sent.set()
            return ok

        response = await self.client.complete(prompt, dispatch)
        if usage := response.usage:
            self.metered += 1
            self.prompt += usage.prompt
            self.output += usage.completion
            self.cached += usage.cached or 0
        if response.error:
            print("provider:", response.error, flush=True)
        await self.release.wait()
        if self.fault:
            self.fault = False
            return replace(response, answer="", error="timeout")
        return response


async def probe(root: Path, model: Observed) -> None:
    for i, case in enumerate(CASES, 1):
        async with opened(root / str(i), model) as chat:
            outcome = await sample(chat, case)
            print(f"B2-{i:02} {outcome} calls={model.calls}", flush=True)
            if outcome != case[-1]:
                raise SystemExit("mismatch; stopped")
    # Real handoffs and receipts. Lose only the first answer at the controlled boundary.
    async with opened(root / "race", model) as chat:
        model.fault = True
        await chat.submit(USER, say(chat, "one", "十分钟后提醒我取件，另外说一句鼓励的话"))
        await idle(chat)
        failed = (await view(chat))["turns"][0]
        assert failed["status"] == "failed" and failed["reason"] == "timeout"
        retry = {
            "kind": "retry",
            "request_id": "two",
            "target": "one",
            "claim": failed["claim"],
            "grant": chat.grants["main"].id,
            "occurred_at": T,
        }
        await chat.submit(USER, retry)
        await chat.submit(USER, retry)
        await idle(chat)
        snapshot = await view(chat)
        assert snapshot["turns"][0]["status"] == "answered" and len(snapshot["usage"]) == 2
        tasks = (await chat.book.snapshot(USER))["tasks"]
        assert isinstance(tasks, list) and len(tasks) == 3
        print("mixed: one task, one manual retry, two distinct usage records")
        model.sent.clear()
        model.release.clear()
        await chat.submit(USER, say(chat, "three", "用一句话介绍春分"))
        await asyncio.wait_for(model.sent.wait(), 20)
        await chat.submit(USER, say(chat, "four", "暂停交材料"))
        await chat.configure(USER, chat.epoch, "main", None)
        model.release.set()
        await idle(chat)
        snapshot = await view(chat)
        assert snapshot["turns"][0]["parts"][0]["kind"] == "pause"
        assert snapshot["turns"][1]["status"] == "revoked" and not snapshot["turns"][1]["answer"]
        assert snapshot["usage"][0]["outcome"] == "late" and snapshot["usage"][0]["usage"]
        print("revoke after write: control accepted, late answer hidden, usage settled")


def main() -> None:
    if len(sys.argv) != 3 or sys.argv[1] != "--authorized-flash" or not __debug__:
        raise SystemExit("explicit --authorized-flash KEY_FILE required")
    digest = hashlib.sha256((EXAMPLES / "b2.json").read_bytes()).hexdigest()
    if digest != "520b63e19fb0bc887388bd35d5346d16a4737937559adad199087d18c4edd7e5":
        raise SystemExit("sample changed")
    try:
        client = DeepSeek(Path(sys.argv[2]).read_text(encoding="utf-8-sig").strip())
    except OSError, ValueError:
        raise SystemExit("credential unavailable") from None
    model = Observed(client)
    try:
        with tempfile.TemporaryDirectory(prefix="hestia-b2-") as tmp:
            asyncio.run(probe(Path(tmp), model))
        assert model.calls == model.metered == 10
    finally:
        print(
            "sent, metered, prompt, cached, output:",
            model.calls,
            model.metered,
            model.prompt,
            model.cached,
            model.output,
        )


if __name__ == "__main__":
    main()
