"""Opt-in Mac + Android Wi-Fi regression. Never approve the interactive M5B identity."""

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, closing
from pathlib import Path
from unittest.mock import patch

from hestia_core.adapters.lan import Channel, identity
from hestia_core.adapters.mac_pairing import MacIdentity, exclusive, new_key
from hestia_core.application.pairing import Pairing
from hestia_core.application.reconciliation import Reconciliation
from hestia_core.bootstrap import SystemClock, local_contract, open_book
from hestia_core.lan_main import Listener, interface, invitation, sample

WINDOW = Path("build/m5b/Pairing.app/Contents/MacOS/HestiaPairing")
PACKAGE = "hestia.android"
RUNNER = PACKAGE + ".test/androidx.test.runner.AndroidJUnitRunner"


class ProbeVault(MacIdentity):
    def __init__(self, run: str) -> None:
        if not re.fullmatch("[0-9a-f]{32}", run):
            raise ValueError("invalid_probe_name")
        self.service = ("local.hestia.m5b.probe." + run).encode()
        super().__init__()


def adb(*args: str, data: bytes = b"") -> bytes:
    return subprocess.check_output(["adb", *args], input=data, timeout=55)


def step(name: str) -> str:
    output = adb(
        "shell",
        "am",
        "instrument",
        "-w",
        "-e",
        "class",
        PACKAGE + ".M5bDeviceTest",
        "-e",
        "step",
        name,
        RUNNER,
    ).decode()
    if not re.search(r"^OK \(1 test\)$", output, re.M):
        # Never copy an invitation, fingerprint or response body into the report.
        lines = [
            s
            for s in output.splitlines()
            if "M5bDeviceTest.kt:" in s
            or "Installation.kt:" in s
            or "Exception:" in s
            or "Error:" in s
        ]
        raise RuntimeError(
            name + ": " + re.sub("[a-fA-F0-9]{8,}", "<redacted>", "\n".join(lines[:5]))
        )
    if name in {"join", "read", "staleIp", "recoverSave", "recoverAck", "yielded"}:
        return adb("exec-out", "run-as", PACKAGE, "cat", "cache/m5b-probe-result").decode()
    return ""


@asynccontextmanager
async def publish(pin: str, port: int) -> AsyncIterator[None]:
    service = await asyncio.create_subprocess_exec(
        WINDOW, "--probe-mdns", stdin=asyncio.subprocess.PIPE
    )
    assert service.stdin
    try:
        service.stdin.write(f"Hestia-{pin[:12]}\n{port}\n".encode())
        await service.stdin.drain()
        await asyncio.sleep(1.5)
        assert service.returncode is None
        yield
    finally:
        service.stdin.close()
        try:
            await asyncio.wait_for(service.wait(), 3)
        except TimeoutError:
            service.terminate()
            await service.wait()


async def approve(channel: Channel, host: str, port: int, *, lose: bool = False) -> str:
    pairing = channel.pairing
    qr = invitation(host, port, channel.pin, pairing.issue())
    png = subprocess.check_output([WINDOW, "--qr-stdin"], input=(qr + "\n").encode(), timeout=5)
    adb("shell", "-T", "run-as", PACKAGE, "sh", "-c", "'cat > cache/m5b-probe.png'", data=png)
    receipt = await asyncio.to_thread(step, "join")
    pending = pairing.candidate
    assert pending and receipt == pending.peer + ":" + pending.attempt
    assert pairing.confirm(pending.attempt, phone=None) == "waiting"
    original = channel.reply
    paired = 0

    def reply(request: bytes, nonce: str) -> bytes:
        nonlocal paired
        response = original(request, nonce)
        if response == b"paired":
            paired += 1
            if lose and paired == 1:
                raise ConnectionResetError("probe: discard final response after commit")
        return response

    with patch.object(channel, "reply", reply):
        await asyncio.to_thread(step, "confirm")
    assert pairing.peer == pending.peer and paired == 1 + int(lose)
    return pending.peer


async def business_probe(
    listener: Listener, address: tuple[str, str], port: int, path: Path
) -> None:
    channel = listener.channel
    assert channel
    peer = await approve(channel, address[0], port)
    await asyncio.to_thread(step, "disabled")
    original = channel.business_reply
    calls: list[bytes] = []

    async def tracked(request: bytes, nonce: str) -> bytes:
        result = await original(request, nonce)
        verb = request.split()[0]
        if verb in (b"act", b"saved") and verb not in calls:
            calls.append(verb)
            assert result.startswith(b"event ")
            raise ConnectionResetError("probe: discard receipt after commit")
        calls.append(verb)
        return result

    def authorized() -> bool:
        return listener.pairing.peer == peer

    with patch.object(channel, "business_reply", tracked):
        async with open_book(path, clock=SystemClock(), submit=lambda _: None) as book:
            sync = Reconciliation(book, local_contract().action)
            channel.business = sync
            await sync.local(peer, "create", "-", authorized)
            await asyncio.to_thread(step, "lostSave")
            saved = await sync.current(peer)
            assert saved and saved.saved_id
            assert (
                await asyncio.to_thread(step, "recoverSave")
                == saved.instance_id + ":" + saved.saved_id
            )
            assert calls == [b"sync", b"saved", b"sync"]
            await asyncio.to_thread(step, "lostAck")
            result = await sync.exchange(peer, "sync", saved.stamp + ".ack", authorized)
            assert result and result.control_id and result.event.acknowledged
            channel.business = None
        async with open_book(path, clock=SystemClock(), submit=lambda _: None) as reopened:
            sync = Reconciliation(reopened, local_contract().action)
            channel.business = listener.business = sync
            assert (
                await asyncio.to_thread(step, "recoverAck")
                == saved.instance_id + ":" + result.control_id
            )
            assert calls[3:] == [b"sync", b"act", b"sync", b"saved"]
            print("1/3 Lost storage and control replies recovered across cold starts; one act OK")
            await sync.local(peer, "yield", result.event.stamp, authorized)
            received = await asyncio.to_thread(step, "yielded")
            yielded = await sync.current(peer)
            assert yielded and yielded.phase == "yielded" and yielded.saved_id
            assert received == saved.instance_id + ":" + yielded.saved_id
            await listener.move(None)
            await asyncio.to_thread(step, "offlineStop")
            await sync.local(peer, "cancel", yielded.stamp, authorized)
            await listener.move(address, port)
            await asyncio.to_thread(step, "cancelWins")
            cancelled = await sync.current(peer)
            assert (
                cancelled and cancelled.cancelled and cancelled.saved_id and not cancelled.stopped
            )
            assert (
                cancelled.generation == 1
                and cancelled.phase == "yielded"
                and cancelled.revision == 3
            )
            print("2/3 Phase 1, offline stop, Mac cancellation, stale outbox rejected OK")
            await sync.local(peer, "create", cancelled.stamp, authorized)
            await asyncio.to_thread(step, "freshStop")
            tasks = await reopened.store.transaction(
                lambda ledger: ledger.tasks(reopened.principal, 0)
            )
            assert len(tasks) == 2 and tasks[0].stopped and not tasks[0].candidates()
            assert tasks[1].status == "cancelled" and not tasks[1].candidates()
            assert listener.pairing.revoke(peer) == "revoked"
            await asyncio.to_thread(step, "businessRevoked")
            assert listener.channel and not listener.channel.reads and not channel.reads
            await listener.move(None)
            print("3/3 Next instance stopped, two distinct alarms, revocation and cache cleanup OK")


async def exercise(vault: ProbeVault, phase: str) -> None:
    address = interface(os.environ.get("M5_INTERFACE") or "en0")
    context, pin = identity(vault.key)
    pairing = Pairing(vault.peer, vault.save, time.monotonic)
    projection = await sample()
    label = json.loads(projection)["tasks"][0]["target"]
    listener = Listener(pairing, pin, context, projection, asyncio.Event())
    await listener.move(address, port=0)
    assert listener.channel and listener.server
    channel = listener.channel
    port = listener.server.sockets[0].getsockname()[1]
    try:
        if phase == "business":
            with tempfile.TemporaryDirectory() as work:
                await business_probe(listener, address, port, Path(work))
        elif phase == "initial":
            assert not vault.peer
            await approve(channel, address[0], port, lose=True)
            assert vault.peer and channel.reads == 0
            assert await asyncio.to_thread(step, "read") == label and channel.reads == 1
            await listener.move(None)
            await asyncio.to_thread(step, "offline")
            # The old IP:port now answers with an unrelated identity. No app request may pass.
            wrong, other = identity(new_key())
            substitute = Listener(pairing, other, wrong, projection, asyncio.Event())
            await substitute.move(address, port)
            try:
                await asyncio.to_thread(step, "wrongPin")
                assert substitute.channel and substitute.channel.reads == 0
            finally:
                await substitute.move(None)
            await listener.move(address, port)
            assert await asyncio.to_thread(step, "read") == label
            assert listener.channel is not channel and listener.channel.reads == 1
            print("1/3 QR decode, lost confirmation, read, outage, wrong pin and rebind OK")
        elif phase == "restart":
            previous = vault.peer
            assert previous
            async with publish(pin, port):
                await asyncio.to_thread(step, "rediscover")
                assert channel.reads == 0
                assert await asyncio.to_thread(step, "staleIp") == label and channel.reads == 1
            assert pairing.revoke(previous) == "revoked"
            await asyncio.to_thread(step, "revoked")
            assert channel.reads == 1
            print(
                "2/3 Mac process restart, Keychain, Wi-Fi mDNS port + stale IP, old key denied OK"
            )
            lost = await approve(channel, address[0], port)
            assert lost != previous
            assert await asyncio.to_thread(step, "read") == label
            await asyncio.to_thread(step, "loseKey")
            await asyncio.to_thread(step, "recover")
            assert vault.peer == lost and pairing.revoke(lost) == "revoked"
            assert await approve(channel, address[0], port) not in {lost, previous}
            assert await asyncio.to_thread(step, "read") == label
            await asyncio.to_thread(step, "revoke")
            assert not vault.peer and not pairing.peer and channel.reads == 3
            print("3/3 Keystore loss, explicit local repair, new keys and phone revocation OK")
        else:
            raise ValueError("invalid_phase")
    finally:
        await listener.move(None)


def main() -> None:
    if not __debug__:
        raise SystemExit("probe requires assertions")
    if len(sys.argv) == 3:
        with closing(ProbeVault(sys.argv[1])) as vault:
            asyncio.run(exercise(vault, sys.argv[2]))
        return
    if adb("get-state").strip() != b"device":
        raise SystemExit("select one authorized device with ANDROID_SERIAL")
    with exclusive():
        run = secrets.token_hex(16)
        step("clean")
        # Release the Security.framework item reference before another process
        # updates it. An old retained reference can make the reread fail with
        # errSecInvalidRecord instead of returning the persisted value.
        with closing(ProbeVault(run)) as vault:
            service = vault.service.decode()
        try:
            phases = ["initial", "restart"]
            if sys.argv[1:] == ["probe-m5c"]:
                phases.append("business")
            for phase in phases:
                subprocess.run(
                    [sys.executable, "-IB", __file__, run, phase], check=True, timeout=180
                )
            with closing(ProbeVault(run)) as reopened:
                assert reopened.peer is None and reopened.key == vault.key
        finally:
            try:
                step("clean")
            finally:
                subprocess.run(
                    ["/usr/bin/security", "delete-generic-password", "-s", service],
                    check=True,
                    capture_output=True,
                )
        print("probe identity removed; ordinary pairing and reminder storage not used")


if __name__ == "__main__":
    main()
