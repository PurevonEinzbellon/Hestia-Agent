"""G13 negative lane only: ask the real X1 oracle to accept a faulty test double."""

from pathlib import Path

import pytest

from hestia_core.adapters.sqlite import writer
from tests.replay.test_x1 import ObjectOnlyLedger, judge, run_set


@pytest.mark.asyncio
async def test_faulty_ledger_against_normal_expectation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(writer, "SqlLedger", ObjectOnlyLedger)
    observed = await run_set(tmp_path / "fault")
    errors = judge(observed)
    count = sum(row.obsolete for row in observed.values())
    print(f"G13 fault: mismatches={len(errors)} obsolete={count}", " ".join(sorted(errors)))
    assert not errors, "X1 rejected the object-only cancellation guard"
