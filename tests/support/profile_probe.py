"""G11: simulate a second launcher, not launchd. The harness provides a temporary cwd."""

import asyncio
import sys
from pathlib import Path

from hestia_core.adapters.isolation import isolated
from hestia_core.bootstrap import MIGRATION, SCHEMA, LocalSink, SystemClock, open_core


async def acquire() -> None:
    profile = Path.cwd()
    compete = sys.argv[1:] == ["--compete"]
    if compete:
        print("ready", flush=True)
        if sys.stdin.readline() != "start\n":
            return
    try:
        async with open_core(profile, clock=SystemClock(), receiver=LocalSink()):
            print("owned", flush=True)
            if compete:
                # Hold the writer until the parent has observed all contenders.
                sys.stdin.readline()
    except RuntimeError as exc:
        if str(exc) != "profile_in_use":
            raise
        print("busy")


if __name__ == "__main__":
    with isolated(Path.cwd(), (SCHEMA, MIGRATION)):
        asyncio.run(acquire())
