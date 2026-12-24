"""G11 requires attributable, bounded evidence, not four green platform claims."""

import csv
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
REGISTER = ROOT / "docs/engineering/M0.4-风险登记.csv"
COLUMNS = "编号,探针,环境与前提,证据类型,结论,复现入口,实测输出,失败原因或未覆盖,替代方式,负责方,最晚验证阶段,证据文件".split(
    ","
)
# This historical snapshot records the scope proved by M0.4 only.
SCOPE = {
    "R01": ("M1", "本机 AppKit 实测", "已证实"),
    "R02": ("M5", "Android 真机安装与启动检查", "受阻"),
    "R03": ("M6", "本机前提检查与合成回放", "受阻"),
    "R04": ("M2", "模拟接收端实测", "已证实"),
}


def records() -> list[dict[str, str]]:
    with REGISTER.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, strict=True)
        assert reader.fieldnames == COLUMNS
        return list(reader)


def validate(rows: list[dict[str, str]]) -> None:
    assert sorted(row["编号"] for row in rows) == sorted(SCOPE)
    for row in rows:
        assert set(row) == set(COLUMNS)
        assert all(value and value.strip() for value in row.values())
        assert (row["最晚验证阶段"], row["证据类型"], row["结论"]) == SCOPE[row["编号"]]
        path = (ROOT / row["证据文件"]).resolve()
        assert path.is_relative_to(ROOT) and path.is_file()
        assert row["复现入口"] in {
            "make check-risks",
            "make check-android",
            "make build-android",
            "make probe-macos-window",
        }


def test_four_risks_with_evidence() -> None:
    validate(records())


@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("结论", "已证实"),
        ("证据类型", "真机实测"),
        ("负责方", ""),
        ("最晚验证阶段", "M6"),
        ("替代方式", " "),
        ("失败原因或未覆盖", ""),
        ("证据文件", "not-present"),
    ],
)
def test_reject_overclaim_or_missing_owner(field: str, bad: str) -> None:
    rows = records()
    phone = next(row for row in rows if row["编号"] == "R02")
    phone[field] = bad
    with pytest.raises(AssertionError):
        validate(rows)


def test_reject_missing_probe() -> None:
    with pytest.raises(AssertionError):
        validate(records()[:-1])
