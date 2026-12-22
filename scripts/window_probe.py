"""G11: manual Mac-only window/timer experiment, separate from routine checks."""

import asyncio
import json
import subprocess
import sys
import tempfile
from collections.abc import Awaitable, Callable
from datetime import timedelta
from pathlib import Path

from hestia_core.bootstrap import LocalSink, SystemClock, open_core
from hestia_core.domain.control import Session

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "contracts/examples/v1/valid.json"


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise RuntimeError(reason)


async def close_before_tick(
    binary: Path, directory: Path, on_exit: Callable[[], Awaitable[None]]
) -> int:
    """Return the measured time between AppKit closure acknowledgement and the callback."""
    process = await asyncio.create_subprocess_exec(
        binary,
        cwd=directory,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    loop = asyncio.get_running_loop()
    tick: asyncio.Future[float] = loop.create_future()
    timer = None
    try:
        async with asyncio.timeout(10):
            if process.stdin is None or process.stdout is None:
                raise RuntimeError("missing_window_pipes")
            require(await process.stdout.readline() == b"visible\n", "window_not_visible")
            # Record the callback's actual timestamp even if the window is slow to exit.
            timer = loop.call_later(1.0, lambda: tick.set_result(loop.time()))
            process.stdin.write(b"close\n")
            await process.stdin.drain()
            process.stdin.close()
            require(await process.stdout.readline() == b"closed\n", "window_not_closed")
            closed = loop.time()
            require(await process.wait() == 0, "window_process_failed")
            await on_exit()
            ready = loop.time()
            fired = await tick
            require(fired > ready, "timer_preceded_window_exit_or_control")
            return round((fired - closed) * 1000)
    finally:
        if timer is not None:
            timer.cancel()
        if process.returncode is None:
            process.kill()
            await process.wait()


async def experiment(binary: Path, directory: Path, *, cancel: bool) -> None:
    messages = json.loads(EXAMPLES.read_bytes())

    def payload(key: str) -> bytes:
        return json.dumps(messages[key]).encode()

    clock, receiver = SystemClock(), LocalSink()
    session = Session("synthetic", "window", clock.now() + timedelta(minutes=1))
    async with open_core(directory, clock=clock, receiver=receiver) as core:
        initial = await core.handle(session, payload("create"))
        require(initial.intents[0].state == "pending", "not_pending")

        async def on_exit() -> None:
            if cancel:
                reply = await core.handle(session, payload("cancel"))
                require(reply.intents[0].state == "cancelled", "cancel_not_committed")

        delay = await close_before_tick(binary, directory, on_exit)
        request = messages["create"]
        await core.handoff(session, request["request_id"], request["intent_id"])
        current = (await core.handle(session, payload("query"))).intents[0]
        if cancel:
            require(
                receiver.count == 0 and current.state == "cancelled" and current.effect is None,
                "cancel_not_honored",
            )
        else:
            require(
                receiver.count == 1
                and current.state == "submitted"
                and current.effect is not None
                and current.effect["effect_status"] == "effect_unknown",
                "handoff_mismatch",
            )
        print(
            json.dumps(
                {
                    "window": "closed",
                    "window_process": "exited",
                    "after_close_ms": delay,
                    "state": current.state,
                    "local_handoffs": receiver.count,
                }
            ),
            flush=True,
        )


def main() -> None:
    if sys.platform != "darwin":
        sys.exit("需要带图形会话的 Mac")
    with tempfile.TemporaryDirectory(prefix="hestia-window-") as tmp:
        folder = Path(tmp)
        binary = folder / "WindowProbe"
        subprocess.run(
            ["swiftc", "-swift-version", "6", ROOT / "tests/probes/Window.swift", "-o", binary],
            cwd=folder,
            check=True,
            timeout=120,
        )
        for cancel in (False, True):
            asyncio.run(
                experiment(binary, folder / ("cancel" if cancel else "allow"), cancel=cancel)
            )


if __name__ == "__main__":
    main()
