"""Opt-in Mac pairing window, separate from production IPC and personal data."""

import asyncio
import json
import re
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from hestia_core.adapters.lan import Channel, identity, subnet
from hestia_core.adapters.mac_pairing import MacIdentity, exclusive
from hestia_core.application.pairing import Pairing
from hestia_core.bootstrap import SystemClock, local_contract, open_book
from hestia_core.domain.control import Session

PORT = 41857


def interface(name: str) -> tuple[str, str]:
    if not re.fullmatch(r"en\d{1,2}", name):
        raise ValueError("invalid_interface")

    def ipconfig(*args: str) -> str:
        return subprocess.check_output(["/usr/sbin/ipconfig", *args], text=True, timeout=3).strip()

    return ipconfig("getifaddr", name), ipconfig("getoption", name, "subnet_mask")


async def sample() -> bytes:
    """Only the isolated book can mint this one projection. Never start its scheduler."""
    clock = SystemClock()
    now = clock.now()
    target = "m5b-" + secrets.token_hex(6)
    action = local_contract().action(
        json.dumps(
            dict(
                protocol_version=1,
                request_id=target,
                occurred_at=int(now.timestamp()),
                kind="memo",
                title="M5B Core 连通测试",
            )
        ).encode()
    )
    session = Session("local-mac", "m5b-isolated", now + timedelta(minutes=1))
    with tempfile.TemporaryDirectory() as work:
        async with open_book(Path(work), clock=clock, submit=lambda _: None) as book:
            await book.handle(session, action)
            snapshot = await book.snapshot(session)
            [task] = cast(list[dict[str, Any]], snapshot["tasks"])
            fields = (
                "target",
                "title",
                "revision",
                "control_version",
                "handoff_owner",
                "handoff_pending",
                "handoff",
            )
            projection = {k: task[k] for k in fields}
    return json.dumps(
        dict(kind="status_projection", client="android", tasks=[projection]),
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()


def invitation(host: str, port: int, pin: str, ticket: str) -> str:
    return f"H5B1:{host}:{port}:{pin}:{ticket}"


async def run(host: str, mask: str, window: Path, vault: MacIdentity) -> None:
    context, pin = identity(vault.key)
    pairing = Pairing(vault.peer, vault.save, time.monotonic)
    update = asyncio.Event()
    channel = Channel(pairing, pin, subnet(host, mask), await sample(), update.set)
    label = json.loads(channel.sample)["tasks"][0]["target"]
    async with await channel.listen(host, PORT, context) as server:
        ui = await asyncio.create_subprocess_exec(
            str(window), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        assert ui.stdin and ui.stdout
        if not pairing.peer:
            pairing.issue()
        try:
            while True:
                pairing.expire()
                candidate = pairing.candidate
                state = dict(
                    qr=invitation(host, PORT, pin, pairing.ticket) if pairing.ticket else "",
                    attempt=candidate.attempt if candidate else "",
                    approved=candidate.mac if candidate else False,
                    peer=pairing.peer or "",
                    sample=label,
                    count=channel.reads,
                    port=PORT,
                    service="Hestia-" + pin[:12],
                )
                ui.stdin.write(json.dumps(state).encode() + b"\n")
                await ui.stdin.drain()
                update.clear()
                read = asyncio.create_task(ui.stdout.readline())
                changed = asyncio.create_task(update.wait())
                done, pending = await asyncio.wait(
                    (read, changed), timeout=1, return_when=asyncio.FIRST_COMPLETED
                )
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if read in done:
                    line = read.result()
                    if not line:
                        break
                    command, _, value = line.decode().strip().partition(" ")
                    if command == "issue" and not pairing.peer:
                        pairing.issue()
                    elif command == "confirm":
                        pairing.confirm(value, phone=None)
                    elif command == "revoke":
                        pairing.revoke(value)
        finally:
            server.close()
            server.abort_clients()
            ui.stdin.close()
            if ui.returncode is None:
                try:
                    await asyncio.wait_for(ui.wait(), 2)
                except TimeoutError:
                    ui.terminate()
                    await ui.wait()


def main() -> int:
    try:
        host, mask = interface(sys.argv[1] if len(sys.argv) > 1 else "en0")
        subnet(host, mask)
        with exclusive(), closing(MacIdentity()) as vault:
            asyncio.run(
                run(
                    host,
                    mask,
                    Path("build/m5b/Pairing.app/Contents/MacOS/HestiaPairing").resolve(),
                    vault,
                )
            )
        return 0
    except KeyboardInterrupt:
        print("M5B 配对窗口已关闭。")
        return 0
    except OSError, ValueError, subprocess.SubprocessError, RuntimeError:
        print("M5B 未启动或已关闭：请检查私网接口、钥匙串、端口占用和配对窗口。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
