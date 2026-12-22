"""Compose the isolated M0 CLI and the M1 local book. mac_main owns the desktop listener."""

import argparse
import asyncio
import hashlib
import json
import platform
import sqlite3
import sys
import tempfile
import time
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from functools import cache
from pathlib import Path
from typing import Never

from hestia_core.adapters.contracts import Contract, ContractError
from hestia_core.adapters.isolation import isolated
from hestia_core.adapters.reminder import ReminderContract
from hestia_core.adapters.sqlite.writer import open_writer
from hestia_core.application.core import Core
from hestia_core.application.ports import Clock, Receiver
from hestia_core.application.reminders import Book
from hestia_core.domain.control import Delivery, Session
from hestia_core.domain.reminder import Notice


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)

    def monotonic(self) -> float:
        return time.monotonic()


class LocalSink:
    """Development only. Handoff does not imply a completed effect."""

    def __init__(self) -> None:
        self.count = 0

    def accept(self, delivery: Delivery) -> None:
        self.count += 1

    def confirmed_at(self, delivery: Delivery) -> datetime | None:
        return None


PACKAGE = Path(__file__).resolve().parent
FROZEN = bool(getattr(sys, "frozen", False))
SCHEMA = (
    PACKAGE / "resources" if FROZEN else PACKAGE.parents[1]
) / "contracts/v1/message.schema.json"
MIGRATION = PACKAGE / "resources/migrations/001_requests.sql"


@cache
def _contract() -> Contract:
    return Contract(SCHEMA)


@asynccontextmanager
async def open_core(directory: Path, *, clock: Clock, receiver: Receiver) -> AsyncGenerator[Core]:
    contract = _contract()
    async with open_writer(directory) as writer:
        yield Core(writer, contract.command, clock, receiver)


async def _demo(directory: Path, steps: list[str]) -> None:
    clock = SystemClock()
    sink = LocalSink()
    session = Session("synthetic", "development", clock.now() + timedelta(hours=1))
    messages = {
        "create": {"kind": "create_request", "request_id": "demo", "intent_id": "a"},
        "cancel": {
            "kind": "cancel_request",
            "request_id": "stop",
            "target_request_id": "demo",
            "scope": "all_intents",
        },
        "status": {"kind": "query_status", "request_id": "query", "target_request_id": "demo"},
    }
    payloads = {
        key: json.dumps(
            {"protocol_version": 1, "occurred_at": "2026-12-22T08:00:00+08:00", **message}
        ).encode()
        for key, message in messages.items()
    }
    started = clock.monotonic()
    rejected = 0
    for invalid in ({"protocol_version": 2}, {"draft": "synthetic"}):
        try:
            _contract().command(json.dumps({**json.loads(payloads["cancel"]), **invalid}).encode())
        except ContractError:
            rejected += 1
    if rejected != 2:
        raise RuntimeError("unexpected_contract")
    print(
        json.dumps(
            {
                "mode": "isolated",
                "frozen": FROZEN,
                "implementation": platform.python_implementation(),
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "schema": hashlib.sha256(SCHEMA.read_bytes()).hexdigest(),
                "migration": hashlib.sha256(MIGRATION.read_bytes()).hexdigest(),
                "rejected": rejected,
                "external": False,
            }
        )
    )
    sequence = iter(steps)
    reopened = False
    while True:
        async with open_core(directory, clock=clock, receiver=sink) as core:
            if reopened:
                print(json.dumps({"step": "reopen"}))
            for step in sequence:
                if step == "reopen":
                    reopened = True
                    break
                if step == "handoff":
                    await core.handoff(session, "demo", "a")
                elif step != "status":
                    await core.handle(session, payloads[step])
                reply = await core.handle(session, payloads["status"])
                intent = reply.intents[0] if reply.intents else None
                print(
                    json.dumps(
                        {
                            "step": step,
                            "state": intent.state if intent else "absent",
                            "restricted": bool(reply.blocks),
                            "handoffs": sink.count,
                            "effect": intent.effect["effect_status"]
                            if intent and intent.effect
                            else None,
                        }
                    )
                )
            else:
                break
    print(json.dumps({"closed": True, "elapsed_ms": round((clock.monotonic() - started) * 1000)}))


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> Never:
        self.exit(2, "invalid_arguments\n")


def main() -> int:
    parser = _Parser(description="仅运行隔离的合成委托；结束时清理本次目录。", allow_abbrev=False)
    parser.add_argument(
        "--steps",
        nargs="+",
        choices=("create", "cancel", "handoff", "reopen", "status"),
        default=["create", "cancel", "reopen", "create", "handoff", "status"],
    )
    args = parser.parse_args()
    try:
        if FROZEN:
            bundle = Path(sys.executable).resolve().parents[1]
            for path in (Path(sys.prefix), Path(sqlite3.__file__), SCHEMA, MIGRATION):
                if not path.resolve().is_relative_to(bundle):
                    raise RuntimeError("external_dependency")
        with tempfile.TemporaryDirectory(prefix="hestia-dev-") as directory:
            with isolated(Path(directory), (SCHEMA, MIGRATION)):
                asyncio.run(_demo(Path(directory), args.steps))
    except OSError, ValueError, RuntimeError, sqlite3.Error:
        print("isolated_run_failed", file=sys.stderr)
        return 1
    return 0


@cache
def local_contract() -> ReminderContract:
    return ReminderContract(SCHEMA.with_name("reminder.schema.json"))


@asynccontextmanager
async def open_book(
    directory: Path, *, clock: Clock, submit: Callable[[Notice], None], witness: Path | None = None
) -> AsyncGenerator[Book]:
    async with open_writer(directory, reminders=True, witness=witness) as writer:
        yield Book(writer, clock, "local-mac", submit)
