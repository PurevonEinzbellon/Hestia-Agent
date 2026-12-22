"""In-process Swift bridge. Only the prevalidated packaged helper loads this library."""

import asyncio
import ctypes
import json
import os
from pathlib import Path

from hestia_core.application.reminders import Book
from hestia_core.domain.reminder import Notice


class Mac:
    def __init__(self, helper: Path, *, notifications: bool) -> None:
        self.app = helper.parents[2]
        self.lib = ctypes.CDLL(str(helper / "Contents/Frameworks/HestiaNative.dylib"))
        self.lib.hestia_results.restype = ctypes.c_void_p
        self.lib.hestia_free.argtypes = [ctypes.c_void_p]
        self.lib.hestia_session.restype = ctypes.c_uint32
        self.session = int(self.lib.hestia_session())
        if not self.session:
            raise PermissionError("no_login_session")
        self.notifications = notifications
        self.loop = asyncio.get_running_loop()
        self.pending = asyncio.Event()
        if self.notifications:
            self.lib.hestia_settings(0)

    def verify(self, fd: int) -> bool:
        return bool(self.lib.hestia_verify(fd, os.fsencode(self.app)))

    def authorization(self, request: bool = False) -> int:
        if not self.notifications:
            return -1
        return int(self.lib.hestia_settings(int(request)))

    def submit(self, notice: Notice) -> None:
        if self.notifications:
            self.lib.hestia_post(notice.operation.encode("ascii"))
            self.loop.call_soon_threadsafe(self.pending.set)

    async def schedule(self, book: Book) -> None:
        # Do not consume a due alarm before the initial settings lookup returns.
        # The endpoint remains available for controls throughout the wait.
        if self.notifications:
            for _ in range(40):
                if book.closing or self.lib.hestia_settings(-1) != -1:
                    break
                await asyncio.sleep(0.05)
        await book.run()

    async def collect(self, book: Book) -> None:
        if not self.notifications:
            return
        fast = 5
        while not book.closing:
            self.pending.clear()
            self.lib.hestia_reconcile()
            self.authorization()
            try:
                async with asyncio.timeout(0.5 if fast else 30):
                    await self.pending.wait()
                fast = 12
            except TimeoutError:
                fast = max(0, fast - 1)
            data = self.lib.hestia_results()
            if data:
                try:
                    observations = json.loads(ctypes.string_at(data))
                finally:
                    self.lib.hestia_free(data)
                for operation, state in observations.items():
                    await book.observe(operation, state)
