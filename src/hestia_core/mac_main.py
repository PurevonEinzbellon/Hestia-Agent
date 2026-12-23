"""Frozen macOS service entry. No user-supplied profile, executable or host."""

import asyncio
import os
import plistlib
import pwd
import signal
import sqlite3
import sys
from pathlib import Path

from hestia_core.adapters.contracts import Contract
from hestia_core.adapters.dialogue import DialogueAPI
from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.application.conversation import Conversation
from hestia_core.bootstrap import FROZEN, SCHEMA, SystemClock, local_contract, open_book


async def main() -> None:
    if not FROZEN or sys.argv[1:] not in ([], ["--manual"], ["--resume"]):
        raise ValueError("invalid_launch")
    os.umask(0o077)
    helper = Path(sys.executable).resolve().parents[2]
    info = plistlib.loads((helper / "Contents/Info.plist").read_bytes())
    app_id = str(info["CFBundleIdentifier"]).removesuffix(".core")
    if app_id not in {"org.hestia.m3a", "org.hestia.m3a.verify", "org.hestia.m3a.check"}:
        raise ValueError("invalid_installation")
    check = app_id == "org.hestia.m3a.check"
    home = Path(os.environ["HOME"] if check else pwd.getpwuid(os.getuid()).pw_dir)
    directory = home / "Library/Application Support" / app_id
    directory.mkdir(parents=True, mode=0o700, exist_ok=True)
    endpoint = directory / "core.sock"
    if (
        directory.is_symlink()
        or directory.stat().st_uid != os.getuid()
        or directory.stat().st_mode & 0o077
        or len(os.fsencode(endpoint)) >= 104
    ):
        raise PermissionError("invalid_profile")
    mode = "manual" if len(sys.argv) > 1 else "agent"
    guard = directory.with_name(app_id + ".guard")
    guard.mkdir(mode=0o700, exist_ok=True)
    if guard.is_symlink() or guard.stat().st_uid != os.getuid() or guard.stat().st_mode & 0o077:
        raise PermissionError("invalid_profile")
    marker = directory / "stopped"
    mac = Mac(helper, notifications=not check)
    async with open_book(
        directory, clock=SystemClock(), submit=mac.submit, witness=guard / "restore.head"
    ) as book:
        if marker.exists():
            if sys.argv[1:] != ["--resume"] and marker.read_text() == str(mac.session):
                return
            marker.unlink()
        chat = Conversation(book)
        await chat.recover()
        api = LocalEndpoint(
            book,
            mac,
            local_contract(),
            marker,
            mode,
            DialogueAPI(chat, Contract(SCHEMA.with_name("conversation.schema.json"))),
        )
        # Only the lock holder can retire the previous listener after a crash.
        if endpoint.is_socket():
            endpoint.unlink()
        server = await asyncio.start_unix_server(api.serve, path=endpoint, backlog=32)
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGTERM, signal.SIGINT):
            loop.add_signal_handler(sig, api.finished.set)
        async with server, asyncio.TaskGroup() as group:
            runner = group.create_task(mac.schedule(book))
            collector = group.create_task(mac.collect(book))
            await api.finished.wait()
            server.close()
            await chat.close()
            runner.cancel()
            collector.cancel()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except OSError, ValueError, RuntimeError, sqlite3.Error, ExceptionGroup:
        raise SystemExit(1) from None
