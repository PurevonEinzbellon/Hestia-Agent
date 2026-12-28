"""Fail-closed aggregation, non-vacuous comparison and bounded cleanup."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from scripts import gate
from scripts.verify_baseline import disposable, evidence

JOBS = ("plan", "portable", "macos", "android")


@pytest.mark.parametrize("name", JOBS)
@pytest.mark.parametrize("outcome", ["failure", "cancelled", "skipped", None])
def test_gate_requires_every_job(
    name: str, outcome: str | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    needs = {job: {"result": "success"} for job in JOBS}
    if outcome is None:
        del needs[name]
    else:
        needs[name]["result"] = outcome
    monkeypatch.setenv("JOB_RESULTS", json.dumps(needs))
    assert gate.main() == 1


def test_gate_only_accepts_complete_success(monkeypatch: pytest.MonkeyPatch) -> None:
    for malformed in ("", "{}", "null", "not json", "[]"):
        monkeypatch.setenv("JOB_RESULTS", malformed)
        assert gate.main() == 1
    needs = {job: {"result": "success"} for job in JOBS}
    monkeypatch.setenv("JOB_RESULTS", json.dumps(needs))
    assert gate.main() == 0


def test_evidence_excludes_noise_but_not_different_outcomes() -> None:
    data = "\n".join(
        [
            "uv 0.14.0 · uv.lock sha256:" + "a" * 64,
            "CPython 3.14.11 GIL=True · SQLite 3.55.0",
            "...HESTIA_SEMANTICS passed=100 sha256=" + "b" * 64,
            "source / nested x2: blocked, handoffs=0, effect=None",
            "source / nested x2: submitted, handoffs=1, effect=effect_unknown",
            "macos: 30 projection checks passed (read model only)",
            "android: 30 projection checks passed (read model only)",
            "android-app: 18 JVM tests passed sha256=" + "c" * 64 + " (no device)",
        ]
    )
    assert evidence(data) == evidence(data + "\nelapsed_ms=42")
    assert evidence(data) != evidence(data.replace("b" * 64, "c" * 64))
    for bad in (
        "",
        data + "\n" + data,
        data.replace("android:", "missing:"),
        data.replace("android-app:", "missing:"),
        data.replace("18 JVM", "0 JVM"),
        data.replace("handoffs=0", "handoffs=1"),
    ):
        with pytest.raises(ValueError, match="missing_or_duplicate_evidence"):
            evidence(bad)


@pytest.mark.parametrize("interrupt", [True, False])
def test_cleanup_only_disposable_state(tmp_path: Path, interrupt: bool) -> None:
    siblings = []
    for profile in ("dev", "production"):
        directory = tmp_path / profile
        directory.mkdir()
        sentinel = directory / "untouched"
        sentinel.write_text(profile)
        siblings.append(sentinel)
    try:
        with disposable(tmp_path) as folder:
            for sentinel in siblings:
                (folder / sentinel.parent.name).symlink_to(
                    sentinel.parent, target_is_directory=True
                )
            with closing(sqlite3.connect(folder / "temporary.sqlite3")) as db:
                db.execute("CREATE TABLE isolated(id INTEGER)")
            if interrupt:
                raise InterruptedError("injected")
    except InterruptedError as exc:
        assert interrupt and str(exc) == "injected"
    assert not folder.exists()
    assert [p.read_text() for p in siblings] == ["dev", "production"]
    assert set(tmp_path.iterdir()) == {p.parent for p in siblings}
