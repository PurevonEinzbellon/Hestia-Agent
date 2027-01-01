"""Opt-in Mac pairing window, separate from production IPC and personal data."""

import asyncio
import json
import os
import re
import secrets
import ssl
import subprocess
import sys
import tempfile
import time
from contextlib import closing
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from hestia_core.adapters.lan import Channel, identity, subnet
from hestia_core.adapters.mac_pairing import MacIdentity, exclusive
from hestia_core.application.pairing import Pairing
from hestia_core.application.reconciliation import Reconciliation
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


class Listener:
    """Bind only a verified private interface; retire stale clients before rebinding."""

    def __init__(
        self,
        pairing: Pairing,
        pin: str,
        context: ssl.SSLContext,
        projection: bytes,
        update: asyncio.Event,
        business: Reconciliation | None = None,
    ) -> None:
        self.pairing, self.pin, self.context = pairing, pin, context
        self.projection, self.update = projection, update
        self.business = business
        self.address: tuple[str, str] | None = None
        self.channel: Channel | None = None
        self.server: asyncio.Server | None = None

    async def move(self, address: tuple[str, str] | None, port: int = PORT) -> None:
        if address == self.address:
            return
        self.pairing.cancel_pending()
        if self.server and self.channel:
            self.channel.close()
            self.server.close()
            self.server.abort_clients()
            await self.server.wait_closed()
            self.address = self.server = self.channel = None
        if address is None:
            return
        network = subnet(*address)
        channel = Channel(
            self.pairing, self.pin, network, self.projection, self.update.set, self.business
        )
        self.server = await channel.listen(address[0], port, self.context)
        self.address, self.channel = address, channel


async def run(name: str, window: Path, vault: MacIdentity, *, m5c: bool = False) -> None:
    if m5c:
        profile = Path.home() / "Library/Application Support/Hestia-M5C"
        due_seconds = int(os.environ.get("M5C_DUE_SECONDS", "600"))
        async with open_book(profile, clock=SystemClock(), submit=lambda _: None) as book:
            await panel(
                name,
                window,
                vault,
                Reconciliation(book, local_contract().action, due_seconds=due_seconds),
            )
    else:
        await panel(name, window, vault, None)


async def panel(
    name: str, window: Path, vault: MacIdentity, business: Reconciliation | None
) -> None:
    context, pin = identity(vault.key)
    pairing = Pairing(vault.peer, vault.save, time.monotonic)
    update = asyncio.Event()
    listener = Listener(pairing, pin, context, await sample(), update, business)
    label = json.loads(listener.projection)["tasks"][0]["target"]
    await listener.move(interface(name))
    try:
        ui = await asyncio.create_subprocess_exec(
            str(window), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE
        )
        assert ui.stdin and ui.stdout
        if not pairing.peer:
            pairing.issue()
        next_check = time.monotonic() + 3
        error = ""
        try:
            while True:
                if time.monotonic() >= next_check:
                    try:
                        await listener.move(await asyncio.to_thread(interface, name))
                    except OSError, ValueError, subprocess.SubprocessError:
                        await listener.move(None)
                    next_check = time.monotonic() + 3
                pairing.expire()
                peer = pairing.peer
                event = None
                if business and peer:
                    try:
                        event = await business.current(peer)
                    except ValueError, PermissionError:
                        error = "记录不可用，请检查隔离库状态。"
                    if pairing.peer != peer:
                        continue
                candidate = pairing.candidate
                host = listener.address[0] if listener.address else ""
                state = dict(
                    qr=invitation(host, PORT, pin, pairing.ticket) if pairing.ticket else "",
                    host=host,
                    attempt=candidate.attempt if candidate else "",
                    approved=candidate.mac if candidate else False,
                    peer=pairing.peer or "",
                    business=business is not None,
                    event=asdict(event) if event else None,
                    stamp=event.stamp if event else "-",
                    error=error,
                    sample=label,
                    count=listener.channel.reads if listener.channel else 0,
                    port=PORT,
                    service="Hestia-" + pin[:12],
                    due_seconds=business.due_seconds if business else 600,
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
                    error = ""
                    if business and command in ("create", "cancel", "yield"):
                        phone, _, stamp = value.partition(" ")

                        def approved(expected: str = phone) -> bool:
                            return pairing.peer == expected

                        try:
                            await business.local(phone, command, stamp, approved)
                        except ValueError, PermissionError:
                            error = "未执行：请核对最新版本、手机回执和交接期限。"
                    elif command == "issue" and not pairing.peer and listener.address:
                        pairing.issue()
                    elif command == "confirm":
                        pairing.confirm(value, phone=None)
                    elif command == "revoke":
                        pairing.revoke(value)
        finally:
            await listener.move(None)
            ui.stdin.close()
            if ui.returncode is None:
                try:
                    await asyncio.wait_for(ui.wait(), 2)
                except TimeoutError:
                    ui.terminate()
                    await ui.wait()
    finally:
        await listener.move(None)


def main() -> int:
    try:
        m5c = sys.argv[1:2] == ["--m5c"]
        args = sys.argv[2:] if m5c else sys.argv[1:]
        name = args[0] if args else "en0"
        subnet(*interface(name))
        with exclusive(), closing(MacIdentity()) as vault:
            asyncio.run(
                run(
                    name,
                    Path("build/m5b/Pairing.app/Contents/MacOS/HestiaPairing").resolve(),
                    vault,
                    m5c=m5c,
                )
            )
        return 0
    except KeyboardInterrupt:
        print("M5 配对窗口已关闭。")
        return 0
    except OSError, ValueError, subprocess.SubprocessError, RuntimeError:
        print("M5 未启动或已关闭：请检查私网接口、钥匙串、端口占用和配对窗口。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
