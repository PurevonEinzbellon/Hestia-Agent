"""G11: simulate a second launcher, not launchd. The harness provides a temporary cwd."""

import asyncio
from pathlib import Path

from hestia_core.adapters.isolation import isolated
from hestia_core.bootstrap import MIGRATION, SCHEMA, LocalSink, SystemClock, open_core


async def acquire() -> None:
    profile = Path.cwd()
    try:
        async with open_core(profile, clock=SystemClock(), receiver=LocalSink()):
            print("owned")
    except RuntimeError as exc:
        if str(exc) != "profile_in_use":
            raise
        print("busy")


if __name__ == "__main__":
    with isolated(Path.cwd(), (SCHEMA, MIGRATION)):
        asyncio.run(acquire())
