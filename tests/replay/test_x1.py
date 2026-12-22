"""G04/G05: independent event generation, shared oracle and test-only mutation."""

import csv
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from itertools import permutations
from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import writer
from hestia_core.adapters.sqlite.ledger import SqlLedger
from hestia_core.bootstrap import open_core
from hestia_core.domain.control import Block, Key, Reply
from tests.support.fixtures import ACTOR, CANCEL, CREATE, QUERY, FakeClock, FakeReceiver

REFERENCE = Path(__file__).resolve().parents[2] / "docs/review/X1-cancel.csv"


class ObjectOnlyLedger(SqlLedger):
    """Keep the receipt, but enforce only the UPDATE of already existing tasks."""

    def blocks(self, key: Key) -> tuple[Block, ...]:
        return ()


@dataclass(frozen=True)
class Observation:
    state: str
    handoffs: int
    obsolete: int


async def run_order(directory: Path, order: str) -> Observation:
    assert not directory.exists(), order
    clock, receiver = FakeClock(), FakeReceiver()
    original: Reply | None = None
    events = iter(order)
    while True:
        async with open_core(directory, clock=clock, receiver=receiver) as core:
            for step in events:
                if step == "B":
                    break
                try:
                    if step == "N":
                        original = await core.handle(ACTOR, CREATE)
                    elif step == "D":
                        retry = await core.handle(ACTOR, CREATE)
                        assert original and retry.receipts == original.receipts, order
                    elif step == "X":
                        await core.handle(ACTOR, CANCEL)
                    elif step == "S":
                        await core.handoff(ACTOR, "request-01", "intent-01")
                except Exception as exc:
                    exc.add_note(f"order={order} step={step}")
                    raise
                clock.advance_wait(1)
            else:
                result = await core.handle(ACTOR, QUERY)
                break

    (branch,) = result.intents
    assert (branch.task_id is None) == (branch.state == "blocked"), order
    if receiver.received:
        assert branch.effect and branch.effect["effect_status"] == "effect_unknown", order
        assert branch.delivery == receiver.received[0], order
    count = len(receiver.received)
    return Observation(branch.state, count, count if order.index("X") < order.index("S") else 0)


async def run_set(directory: Path) -> dict[str, Observation]:
    observations: dict[str, Observation] = {}
    for permutation in permutations("NDXSB"):
        order = "".join(permutation)
        if order.index("N") < min(order.index("D"), order.index("S")):
            try:
                observations[order] = await run_order(directory / order, order)
            except Exception as exc:
                raise AssertionError(f"request-01: {order}") from exc
    return observations


def judge(observations: dict[str, Observation]) -> set[str]:
    with REFERENCE.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream, strict=True))
    assert len(rows) == len(observations) == 40
    assert {row["order"] for row in rows} == observations.keys()
    errors = set()
    for row in rows:
        order = row["order"]
        assert int(row["cancel_before_submit"]) == (order.index("X") < order.index("S"))
        expected = row["request_guard"]
        if observations[order] != Observation(expected, int(expected == "submitted"), 0):
            errors.add(order)
    return errors


@pytest.mark.asyncio
async def test_x1_two_clean_runs(
    tmp_path: Path, record_property: Callable[[str, object], None]
) -> None:
    first = await run_set(tmp_path / "first")
    second = await run_set(tmp_path / "second")
    for observed in (first, second):
        errors = judge(observed)
        assert not errors, {order: observed[order] for order in errors}
        assert Counter(row.state for row in observed.values()) == {
            "blocked": 10,
            "cancelled": 15,
            "submitted": 15,
        }
    assert first == second
    record_property(
        "x1",
        [(order, row.state, row.handoffs, row.obsolete) for order, row in sorted(first.items())],
    )
    print("G04 X1: 40/40 x 2; blocked=10 cancelled=15 submitted=15 obsolete=0")


@pytest.mark.asyncio
async def test_x1_object_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, record_property: Callable[[str, object], None]
) -> None:
    monkeypatch.setattr(writer, "SqlLedger", ObjectOnlyLedger)
    observed = await run_set(tmp_path / "mutant")
    errors = judge(observed)
    with REFERENCE.open(encoding="utf-8", newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert errors == {row["order"] for row in rows if row["obsolete_submit"] == "1"}
    assert len(errors) == sum(value.obsolete for value in observed.values()) == 10
    for row in rows:
        result = observed[row["order"]]
        assert (result.state, result.obsolete) == (
            row["object_only"],
            int(row["obsolete_submit"]),
        ), row["order"]
    record_property("mutant", sorted(errors))
    print("G05 X1: 10 obsolete handoffs detected:", " ".join(sorted(errors)))
