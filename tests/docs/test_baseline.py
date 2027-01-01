"""V147: read only the authoritative table columns, not experiment identifiers."""

import csv
import re
from collections import Counter
from graphlib import TopologicalSorter
from pathlib import Path
from urllib.parse import unquote

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
MAIN = (DOCS / "项目设计文档.md").read_text(encoding="utf-8")


def numbered(text: str, header: str, prefix: str, count: int) -> list[list[str]]:
    assert text.count(header) == 1
    block = text.split(header)[1].split("\n\n", 1)[0].strip().splitlines()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in block[1:]]
    assert [row[0] for row in rows] == [f"{prefix}{i:02}" for i in range(1, count + 1)]
    assert all(len(row) == 3 and all(row) for row in rows)
    return rows


def read_table(relative: str, header: str) -> list[list[str]]:
    with (DOCS / relative).open(encoding="utf-8-sig", newline="") as stream:
        columns, *rows = csv.reader(stream, strict=True)
    assert columns == header.split(",")
    assert all(len(row) == len(columns) for row in rows)
    return rows


def test_baseline_and_phasing() -> None:
    numbered(MAIN, "| 编号 | 决策 | 对后续设计的约束 |", "D", 63)
    scenarios = numbered(MAIN, "| 编号 | 输入或故障 | 应观察到的结果 |", "V", 161)
    phases = read_table("planning/阶段依赖.csv", "阶段,交付目标,直接前置,证据,回退,状态")
    plan = {row[0]: set(row[2].split(";")) if row[2] else set() for row in phases}
    assert len(phases) == len(plan) == 15
    assert set(TopologicalSorter(plan).static_order()) == plan.keys()
    assert not plan["M0"]
    closure = set(plan["M7"])
    for stage in reversed(list(TopologicalSorter(plan).static_order())):
        if stage in closure:
            closure.update(plan[stage])
    assert closure == {f"M{i}" for i in range(7)}

    rows = read_table("planning/场景分期.csv", "场景,输入或故障,预期,主验收阶段,前置切片,状态")
    assert [row[:3] for row in rows] == scenarios
    assert Counter(row[3] for row in rows) == {
        "M0": 6,
        "M1": 3,
        "M2": 9,
        "M3": 7,
        "M4": 8,
        "M5": 8,
        "M6": 3,
        "M7": 21,
        "F1": 7,
        "F2": 27,
        "F3": 32,
        "F4": 12,
        "F5": 9,
        "T1": 8,
        "T2": 1,
    }
    assert sum(bool(row[4]) for row in rows if not row[3].startswith("M")) == 84
    assert {row[0] for row in rows if row[3] == "M0"} == {
        "V147",
        "V156",
        "V157",
        "V159",
        "V160",
        "V161",
    }
    for row in rows:
        assert row[5]
        if row[4]:
            assert all(part.split()[0] in plan for part in row[4].split("；"))

    gates = read_table(
        "engineering/M0-验收清单.csv", "编号,阶段,性质,对应场景,实验与故障,必须留下的证据,状态"
    )
    assert [g[0] for g in gates] == [f"G{i:02}" for i in range(1, 18)]
    assert [g[3] for g in gates if g[1] == "0.1"] == ["V147", "V156", "V159"]
    for gate in gates:
        assert all(gate)
        phase = "M0" if gate[1].startswith("0.") else gate[1]
        assert phase in plan
        (scenario,) = [row for row in rows if row[0] == gate[3]]
        assert phase == scenario[3] or phase in scenario[4]


def test_number_noise_and_holes() -> None:
    header = "| id | key | value |"
    text = f"{header}\n|---|---|---|\n| V01 | D17 | Day01 |\n| V02 | x | y |\n\n| V03 | a | b |"
    assert len(numbered(text + "\n04.week:V01", header, "V", 2)) == 2
    for wrong in ("V01", "V03", "D02"):
        with pytest.raises(AssertionError):
            numbered(text.replace("V02", wrong), header, "V", 2)


def test_local_links() -> None:
    sources = {
        p: p.read_text(encoding="utf-8")
        for p in [ROOT / "README.md", *DOCS.rglob("*.md"), *(ROOT / "contracts").rglob("*.md")]
    }
    anchors = {p: re.findall(r'<a id="([^"]+)">', text) for p, text in sources.items()}
    incoming: set[Path] = set()
    for path, ids in anchors.items():
        assert len(ids) == len(set(ids)), path
    for path, text in sources.items():
        for url in re.findall(r"\]\(([^)]+)\)", text):
            if url.startswith(("https://", "http://")):
                continue
            name, _, anchor = unquote(url).partition("#")
            target = (path.parent / name).resolve() if name else path
            assert target.is_relative_to(ROOT) and target.is_file(), (path.name, url)
            if path != target:
                incoming.add(target)
            if anchor:
                assert anchor in anchors[target], (path.name, url)
    assert not set(sources).difference(incoming, {ROOT / "README.md"})
