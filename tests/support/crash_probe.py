"""Exit a disposable test child without running cleanup. Never imported by Core."""

import asyncio
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from hestia_core.adapters.sqlite import writer
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.bootstrap import LocalSink, SystemClock, open_core
from hestia_core.domain.control import Delivery, Key, Message, Session


class ExitBeforeCommit(SqlLedger):
    def save_receipts(self, key: Key, receipts: tuple[Message, ...]) -> None:
        super().save_receipts(key, receipts)
        os._exit(41)


class ExitAtReceiver(LocalSink):
    def accept(self, delivery: Delivery) -> None:
        super().accept(delivery)
        os.write(1, delivery.attempt_id.encode())
        os._exit(43)


async def probe(point: str) -> None:
    session = Session("actor-a", "child", datetime.max.replace(tzinfo=UTC))
    async with open_core(Path.cwd(), clock=SystemClock(), receiver=ExitAtReceiver()) as core:
        if point == "before":
            with patch.object(writer, "SqlLedger", ExitBeforeCommit):
                await core.handle(session, sys.stdin.buffer.read())
        elif point == "after":
            await core.handle(session, sys.stdin.buffer.read())
            os._exit(42)
        elif point == "handoff":
            await core.handle(session, sys.stdin.buffer.read())
            await core.handoff(session, "request-01", "intent-01")


if __name__ == "__main__":
    asyncio.run(probe(sys.argv[1]))
