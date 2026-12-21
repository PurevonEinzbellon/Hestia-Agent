"""G08: build an ad hoc sample, discard its entire build tree, then verify it."""

import hashlib
import json
import platform
import plistlib
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = Path("contracts/v1/message.schema.json")
SQL = Path("src/hestia_core/resources/migrations/001_requests.sql")
SHELL = Path("Contents/MacOS/Hestia")
HELPER = Path("Contents/Helpers/HestiaCore.app")
BINARY = HELPER / "Contents/MacOS/HestiaCore"
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def require(condition: bool, message: str) -> None:
    if not condition:
        sys.exit(message)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def clean_env(directory: Path) -> dict[str, str]:
    return {"PATH": "/usr/bin:/bin", "HOME": str(directory), "TMPDIR": str(directory)}


def build(stage: Path, uv: Path) -> Path:
    env = clean_env(stage) | {
        "UV_CACHE_DIR": str(ROOT / ".tools/cache"),
        "UV_LINK_MODE": "copy",
        "UV_OFFLINE": "1",
        "PYINSTALLER_CONFIG_DIR": str(stage / "cache"),
    }

    def run(*command: str | Path) -> None:
        subprocess.run(command, cwd=stage, env=env, check=True, timeout=240)

    # Only copy a project-managed distribution; never relocate an existing toolchain.
    base = Path(sys.base_prefix).resolve()
    require(
        base.is_relative_to((ROOT / ".tools/python").resolve()),
        "请用 make install-tools 准备项目解释器",
    )
    shutil.copytree(base, stage / "python", symlinks=True)
    for path in (Path("pyproject.toml"), Path("uv.lock"), SCHEMA):
        (stage / path).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / path, stage / path)
    shutil.copytree(
        ROOT / "src", stage / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc")
    )
    run(
        uv,
        "--no-config",
        "sync",
        "--locked",
        "--offline",
        "--no-python-downloads",
        "--no-dev",
        "--group",
        "bundle",
        "--python",
        stage / "python/bin/python3.14",
    )
    py = stage / ".venv/bin/python"
    require(py.resolve().is_relative_to(stage / "python"), "构建解释器未隔离")
    run(
        py,
        "-IB",
        "-m",
        "PyInstaller",
        "--log-level",
        "WARN",
        "--onedir",
        "--windowed",
        "--name",
        "HestiaCore",
        "--osx-bundle-identifier",
        "org.hestia.probe.core",
        "--add-data",
        f"{SCHEMA}:hestia_core/resources/contracts/v1",
        "--add-data",
        f"{SQL}:hestia_core/resources/migrations",
        "--exclude-module",
        "pytest",
        "src/hestia_core/__main__.py",
    )

    app = stage / "Hestia.app"
    shutil.copytree(stage / "dist/HestiaCore.app", app / HELPER, symlinks=True)
    run("codesign", "--verify", "--deep", "--strict", app / HELPER)
    (app / SHELL).parent.mkdir()
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": "org.hestia.probe",
                "CFBundleExecutable": "Hestia",
                "CFBundleName": "Hestia",
                "CFBundlePackageType": "APPL",
                "CFBundleVersion": VERSION,
                "CFBundleShortVersionString": VERSION,
                "LSMinimumSystemVersion": "15.0",
            }
        )
    )
    template = ROOT / "packaging/macos/org.hestia.probe.core.plist"
    plist = app / "Contents/Library/LaunchAgents" / template.name
    plist.parent.mkdir(parents=True)
    shutil.copyfile(template, plist)
    run("plutil", "-lint", plist)
    require(plistlib.loads(plist.read_bytes())["BundleProgram"] == str(BINARY), "代理模板目标不符")
    probe = ROOT / "apps/macos/Probe"
    run("swiftc", "-version")
    run("xcrun", "--show-sdk-version")
    run(
        "swiftc",
        "-swift-version",
        "6",
        "-target",
        "arm64-apple-macos15.0",
        probe / "main.swift",
        probe / "Projection.swift",
        "-o",
        app / SHELL,
    )
    run("codesign", "--force", "--sign", "-", app)
    return app


def verify_layout(app: Path) -> None:
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    resources = app / HELPER / "Contents/Resources/hestia_core/resources"
    for path, original in (
        (resources / SCHEMA, ROOT / SCHEMA),
        (resources / "migrations" / SQL.name, ROOT / SQL),
    ):
        require(digest(path) == digest(original), "随包资源与源文件不一致")
    for path in app.rglob("*"):
        if path.is_symlink():
            require(path.resolve(strict=True).is_relative_to(app), "样包引用外部文件")
        require(
            path.name not in {"X1-cancel.csv", "scenarios.json", "projections.json"},
            "不应打包测试答案",
        )


def capture(
    command: list[str | Path], steps: list[str], *, frozen: bool
) -> list[dict[str, object]]:
    with tempfile.TemporaryDirectory(prefix="empty cwd ") as tmp:
        folder = Path(tmp)
        result = subprocess.run(
            [*command, "--steps", *steps],
            cwd=folder,
            env=clean_env(folder),
            capture_output=True,
            timeout=30,
        )
        require(result.returncode == 0 and not result.stderr, "隔离启动失败或有额外诊断")
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        require(
            rows[0]
            == {
                "mode": "isolated",
                "implementation": "CPython",
                "python": platform.python_version(),
                "sqlite": sqlite3.sqlite_version,
                "schema": digest(ROOT / SCHEMA),
                "migration": digest(ROOT / SQL),
                "frozen": frozen,
                "rejected": 2,
                "external": False,
            },
            "程序版本、资源、契约负例或运行模式不符",
        )
        require(
            rows[-1].get("closed") is True and set(rows[-1]) == {"closed", "elapsed_ms"},
            "未正常关闭",
        )
        states = rows[1:-1]
        require([row["step"] for row in states] == steps, "步骤不完整")
        return states


def compare(app: Path) -> None:
    for steps, state, count, effect in (
        ("cancel reopen create create handoff status", "blocked", 0, None),
        ("create handoff cancel reopen create handoff status", "submitted", 1, "effect_unknown"),
    ):
        source = capture([sys.executable, "-IB", "-m", "hestia_core"], steps.split(), frozen=False)
        require(
            source[-1]
            == {
                "step": "status",
                "restricted": True,
                "state": state,
                "handoffs": count,
                "effect": effect,
            },
            "源码业务结果不符",
        )
        for _ in range(2):
            nested = capture([app / SHELL], steps.split(), frozen=True)
            require(nested == source, "冻结态与源码步骤不符")
        print(f"source / nested x2: {state}, handoffs={count}, effect={effect}", flush=True)


def main() -> None:
    require(sys.platform == "darwin" and platform.machine() == "arm64", "需要 Apple Silicon Mac")
    output = ROOT / "build"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hestia-stage-") as tmp:
        stage = Path(tmp).resolve()
        built = build(stage, Path(sys.argv[1]).absolute())
        destination = Path(tempfile.mkdtemp(prefix=f"Hestia {VERSION} sample ", dir=output))
        app = destination / built.name
        shutil.move(built, app)
    require(not stage.exists(), "原构建环境仍存在")
    verify_layout(app)
    compare(app)
    subprocess.run(
        [sys.executable, "-IB", ROOT / "scripts/consumers.py", "macos", app / SHELL], check=True
    )
    print(f"ad hoc CLI sample: {app.relative_to(ROOT)}", flush=True)


if __name__ == "__main__":
    main()
