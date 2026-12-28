"""Validate the portable check plan before installing dependencies."""

import csv
import os
import re
import subprocess
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_names(text: str) -> set[str]:
    return set(re.findall(r"^\s*(?:async\s+)?def (test_\w+)\(", text, re.MULTILINE))


def check_base(base: str) -> None:
    if not re.fullmatch("[0-9a-f]{40}", base):
        raise SystemExit("无效的 PR 基线")

    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=ROOT, text=True)

    paths = git("ls-tree", "-rz", "--name-only", base, "--", "tests", "tools/checks.toml").split(
        "\0"
    )
    if "tools/checks.toml" in paths:
        old = tomllib.loads(git("show", f"{base}:tools/checks.toml"))
        new = tomllib.loads((ROOT / "tools/checks.toml").read_text())
        if (
            not set(old["required"]).issubset(new["required"])
            or not old["suites"].items() <= new["suites"].items()
        ):
            raise SystemExit("基线检查范围收窄，需复核")
    for path in paths:
        if path.endswith(".py"):
            current = ROOT / path
            if not current.is_file() or test_names(git("show", f"{base}:{path}")) - test_names(
                current.read_text()
            ):
                raise SystemExit("基线测试被移除或改名，需复核")


def main() -> None:
    plan = tomllib.loads((ROOT / "tools/checks.toml").read_text())
    if plan["stage"] != "M5-development" or plan["required"] != ["portable", "macos", "android"]:
        raise SystemExit("检查计划与当前阶段不符")
    if plan["suites"] != {
        "check-core": "tests/unit",
        "check-contracts": "tests/contract",
        "check-docs": "tests/docs",
        "check-integration": "tests/integration",
        "check-replay": "tests/replay",
        "check-boundaries": "tests/fault",
        "check-risks": "tests/risks",
        "check-handoff": "tests/handoff",
        "check-m1": "tests/m1",
        "check-m2": "tests/m2",
        "check-m3a": "tests/m3a",
        "check-m3b": "tests/m3b",
        "check-m3c": "tests/m3c",
        "check-m3d": "tests/m3d",
        "check-m5": "tests/m5",
    }:
        raise SystemExit("公共检查集不完整")
    for suite in plan["suites"].values():
        if not any((ROOT / suite).glob("test_*.py")):
            raise SystemExit("缺少必需测试")
    expected = ["0.1"] * 3 + ["0.2"] * 4 + ["0.3"] * 3 + ["0.4"] + ["0.5"] * 3
    with (ROOT / "docs/engineering/M0-验收清单.csv").open(encoding="utf-8", newline="") as stream:
        gates = [
            (row["编号"], row["阶段"]) for row in csv.DictReader(stream) if row["阶段"] in expected
        ]
    if gates != [(f"G{i:02}", stage) for i, stage in enumerate(expected, 1)]:
        raise SystemExit("M0.1–M0.5 验收项不完整")
    for path in (
        "scripts/macos.py",
        "contracts/v1/conversation.schema.json",
        "contracts/examples/v1/b2.json",
        "src/hestia_core/resources/migrations/003_conversation.sql",
        "src/hestia_core/resources/migrations/004_restore_guard.sql",
        "src/hestia_core/resources/migrations/005_memory.sql",
        "src/hestia_core/resources/migrations/006_memory_dependencies.sql",
        "src/hestia_core/domain/handoff.py",
        "apps/macos/Hestia/Memory.swift",
        "contracts/v1/reminder.schema.json",
        "apps/macos/Hestia/Main.swift",
        "apps/macos/Native/Notifications.swift",
        "tests/probes/Acceptance.swift",
        "src/hestia_core/resources/migrations/002_local.sql",
        "scripts/consumers.py",
        "apps/macos/Probe/Projection.swift",
        "apps/macos/Probe/main.swift",
        "apps/android/probe/Projection.kt",
        "apps/android/gradlew",
        "apps/android/gradle/wrapper/gradle-wrapper.jar",
        "apps/android/app/build.gradle.kts",
        "scripts/android.py",
        "contracts/examples/v1/handoff/timeline.json",
        "tests/probes/NotificationOrdering.swift",
        "tools/kotlin.toml",
        "docs/engineering/M0.4-风险登记.csv",
        "scripts/window_probe.py",
        "tests/probes/Window.swift",
        "tests/probes/guard_fault.py",
        "scripts/gate.py",
        "scripts/verify_baseline.py",
    ):
        if not (ROOT / path).is_file():
            raise SystemExit("缺少必需消费方、打包目标或风险探针")
    if base := os.getenv("PR_BASE_SHA"):
        check_base(base)
    print(
        "M5 development: persistent handoff state + M0–M3 regression · portable / macos / android · 不启动实机探针"
    )


if __name__ == "__main__":
    main()
