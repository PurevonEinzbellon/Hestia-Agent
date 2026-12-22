"""Interrupt one actual writer process. No crash flags in production."""

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import patch

from hestia_core.adapters.sqlite import writer
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.bootstrap import open_book
from hestia_core.domain.reminder import Notice, Reminder

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from tests.support.fixtures import FakeClock  # noqa: E402
from tests.support.promises import USER, alarm  # noqa: E402

POINT = sys.argv[1]


class Interrupt(SqlLedger):
    def put(self, principal: str, reminder: Reminder) -> None:
        super().put(principal, reminder)
        if POINT == "before_admit":
            os._exit(71)

    def observe(self, principal: str, operation: str, result: str, at: int) -> bool:
        super().observe(principal, operation, result, at)
        os._exit(75)


def handoff(n: Notice) -> None:
    if POINT == "before_transfer":
        os._exit(73)
    Path("receiver").write_text(n.operation)
    if POINT == "after_transfer":
        os._exit(74)


async def main() -> None:
    async with open_book(Path.cwd(), clock=FakeClock(), submit=handoff) as book:
        await book.handle(USER, alarm())
        if POINT == "after_admit":
            os._exit(72)
        await book.tick()
        await book.observe(Path("receiver").read_text(), "system")


with patch.object(writer, "SqlLedger", Interrupt):
    asyncio.run(main())
