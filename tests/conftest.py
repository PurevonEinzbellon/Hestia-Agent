"""Portable suite: no external sockets, silent skips or empty required suites."""

import hashlib
import json
import sys
from pathlib import Path

import pytest


def _offline(event: str, args: tuple[object, ...]) -> None:
    if event in {
        "socket.connect",
        "socket.getaddrinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.sendto",
        "socket.sendmsg",
    }:
        raise PermissionError("network_disabled")


sys.addaudithook(_offline)


def pytest_collection_finish(session: pytest.Session) -> None:
    for arg in session.config.args:
        folder = Path(arg)
        if folder.is_dir() and not any(
            item.path.is_relative_to(folder.resolve()) for item in session.items
        ):
            raise pytest.UsageError(f"empty suite: {arg}")


def pytest_sessionfinish(session: pytest.Session) -> None:
    reporter = session.config.pluginmanager.get_plugin("terminalreporter")
    if reporter is not None and any(
        reporter.stats.get(key) for key in ("skipped", "xfailed", "xpassed")
    ):
        session.exitstatus = pytest.ExitCode.TESTS_FAILED
    if reporter is not None and session.exitstatus == pytest.ExitCode.OK:
        # Stable outcomes only: never serialize paths, raw logs or execution times.
        passed = reporter.stats.get("passed", [])
        facts = sorted((item.nodeid, item.user_properties) for item in passed)
        if not facts or len(facts) != session.testscollected:
            session.exitstatus = pytest.ExitCode.TESTS_FAILED
            return
        digest = hashlib.sha256(json.dumps(facts, sort_keys=True).encode()).hexdigest()
        reporter.write_line(f"HESTIA_SEMANTICS passed={len(facts)} sha256={digest}")
