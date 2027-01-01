"""Build and verify the G08 CLI sample and isolated M3 desktop variants."""

import hashlib
import json
import platform
import plistlib
import shutil
import signal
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


def build(stage: Path, uv: Path, mode: str = "probe") -> Path:
    identifier = {
        "probe": "org.hestia.probe",
        "app": "org.hestia.m3a",
        "verify": "org.hestia.m3a.verify",
        "check": "org.hestia.m3a.check",
    }[mode]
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
    for path in (
        Path("pyproject.toml"),
        Path("uv.lock"),
        SCHEMA,
        SCHEMA.with_name("reminder.schema.json"),
        SCHEMA.with_name("conversation.schema.json"),
    ):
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
        identifier + ".core",
        "--add-data",
        f"{SCHEMA.parent}:hestia_core/resources/contracts/v1",
        "--add-data",
        f"{SQL.parent}:hestia_core/resources/migrations",
        "--exclude-module",
        "pytest",
        "src/hestia_core/__main__.py" if mode == "probe" else "src/hestia_core/mac_main.py",
    )

    app = stage / "Hestia.app"
    shutil.copytree(stage / "dist/HestiaCore.app", app / HELPER, symlinks=True)
    run("codesign", "--verify", "--deep", "--strict", app / HELPER)
    (app / SHELL).parent.mkdir()
    (app / "Contents/Info.plist").write_bytes(
        plistlib.dumps(
            {
                "CFBundleIdentifier": identifier,
                "LSUIElement": True,
                "CFBundleExecutable": "Hestia",
                "CFBundleName": "Hestia",
                "CFBundlePackageType": "APPL",
                "CFBundleVersion": VERSION,
                "CFBundleShortVersionString": VERSION,
                "LSMinimumSystemVersion": "15.0",
            }
        )
    )
    if mode != "probe":
        swift = ROOT / "apps/macos"
        compiler = ["swiftc", "-swift-version", "6", "-target", "arm64-apple-macos15.0"]
        contents = app / HELPER / "Contents"
        lib = contents / "Frameworks/HestiaNative.dylib"
        run(*compiler, "-emit-library", *sorted((swift / "Native").glob("*.swift")), "-o", lib)
        run("codesign", "--force", "--sign", "-", lib)
        info = contents / "Info.plist"
        info.write_bytes(
            plistlib.dumps(
                plistlib.loads(info.read_bytes())
                | {
                    "CFBundleName": "Hestia Reminders",
                    "CFBundleDisplayName": "Hestia 提醒",
                    "LSUIElement": True,
                    "CFBundleShortVersionString": VERSION,
                    "CFBundleVersion": VERSION,
                }
            )
        )
        run("codesign", "--force", "--sign", "-", app / HELPER)
        extra: list[str | Path] = (
            [] if mode == "app" else ["-D", "ACCEPTANCE", ROOT / "tests/probes/Acceptance.swift"]
        )
        run(
            *compiler,
            *extra,
            *sorted((swift / "Hestia").glob("*.swift")),
            swift / "Native/Peer.swift",
            "-o",
            app / SHELL,
        )
        agent = app / "Contents/Library/LaunchAgents" / (identifier + ".core.plist")
        agent.parent.mkdir(parents=True)
        metadata = plistlib.loads((ROOT / "packaging/macos/org.hestia.m1.core.plist").read_bytes())
        metadata["Label"] = identifier + ".core"
        require(metadata["BundleProgram"] == str(BINARY), "代理入口不匹配")
        agent.write_bytes(plistlib.dumps(metadata))
        run("plutil", "-lint", agent)
        run("codesign", "--force", "--sign", "-", app)
        return app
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
            require(
                path.resolve(strict=True).is_relative_to(app),
                f"样包引用外部文件: {path.relative_to(app)}",
            )
        require(
            path.name not in {"X1-cancel.csv", "scenarios.json", "projections.json"},
            "不应打包测试答案",
        )


def capture(
    command: list[str | Path], steps: tuple[str, ...], *, frozen: bool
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
        require(tuple(row["step"] for row in states) == steps, "步骤不完整")
        return states


def compare(app: Path) -> None:
    for scenario, state, count, effect in (
        ("cancel reopen create create handoff status", "blocked", 0, None),
        ("create handoff cancel reopen create handoff status", "submitted", 1, "effect_unknown"),
    ):
        steps = tuple(scenario.split())
        source = capture([sys.executable, "-IB", "-m", "hestia_core"], steps, frozen=False)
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
            nested = capture([app / SHELL], steps, frozen=True)
            require(nested == source, "冻结态与源码步骤不符")
        print(f"source / nested x2: {state}, handoffs={count}, effect={effect}", flush=True)


def check_crash_recovery(app: Path, home: Path) -> None:
    """Only interrupt the dedicated check child created here, never a registered service."""
    bundle = plistlib.loads((app / "Contents/Info.plist").read_bytes())
    helper = plistlib.loads((app / HELPER / "Contents/Info.plist").read_bytes())
    require(
        bundle["CFBundleIdentifier"] == "org.hestia.m3a.check"
        and helper["CFBundleIdentifier"] == "org.hestia.m3a.check.core"
        and not any(home.iterdir()),
        "仅限空目录和合成检查身份",
    )
    env = clean_env(home)
    socket = home / "Library/Application Support/org.hestia.m3a.check/core.sock"
    with subprocess.Popen([app / BINARY, "--manual"], env=env) as child:
        try:
            subprocess.run([app / SHELL, "crash-seed"], env=env, check=True, timeout=15)
            require(child.poll() is None and socket.is_socket(), "未见合成 Core 监听")
        finally:
            if child.poll() is None:
                child.kill()
            child.wait(timeout=10)
        require(child.returncode == -signal.SIGKILL and socket.is_socket(), "未复现套接字残留")
    subprocess.run([app / SHELL, "crash-recover"], env=env, check=True, timeout=25)
    require(not socket.exists() and (socket.parent / "stopped").is_file(), "重开后排空未完成")


def check_pairing_panel(tmp: Path) -> None:
    binary = tmp / "check-pairing"
    subprocess.run(
        [
            "swiftc",
            "-swift-version",
            "6",
            "-target",
            "arm64-apple-macos15.0",
            ROOT / "apps/macos/Pairing/main.swift",
            "-o",
            binary,
        ],
        check=True,
        timeout=60,
    )
    event = json.loads((ROOT / "contracts/examples/v1/handoff/m5c.json").read_text())["event"]
    text = subprocess.check_output(
        [binary, "--check-event"], input=json.dumps(event), text=True, timeout=10
    )
    require(
        all(
            token in text
            for token in (
                event["instance_id"],
                "已知晓（非完成）",
                "旧交接版本失效",
                "手机系统未登记",
                "待核",
            )
        ),
        "M5C 隔离对账卡与共享样例不一致",
    )
    print("M5C panel: shared event and stale handoff checked (no device)")


def desktop(uv: Path, mode: str) -> None:
    output = ROOT / "build"
    output.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="hestia-stage-") as tmp:
        built = build(Path(tmp).resolve(), uv, mode)
        if mode == "check":
            destination = Path(tmp).resolve() / "run"
            destination.mkdir()
        else:
            destination = Path(tempfile.mkdtemp(prefix=f"Hestia M3 {mode} ", dir=output))
        app = destination / built.name
        shutil.move(built, app)
        verify_layout(app)
        for path in [
            SCHEMA.with_name("reminder.schema.json"),
            Path("migrations/002_local.sql"),
            SCHEMA.with_name("conversation.schema.json"),
            Path("migrations/003_conversation.sql"),
            Path("migrations/004_restore_guard.sql"),
            Path("migrations/005_memory.sql"),
            Path("migrations/006_memory_dependencies.sql"),
        ]:
            source = ROOT / path if path.suffix == ".json" else ROOT / SQL.parent / path.name
            require(
                digest(app / HELPER / "Contents/Resources/hestia_core/resources" / path)
                == digest(source),
                "随包 M3 资源不一致",
            )
        if mode == "check":
            check_pairing_panel(Path(tmp))
            native = Path(tmp) / "check-settings"
            subprocess.run(
                [
                    "swiftc",
                    "-swift-version",
                    "6",
                    "-target",
                    "arm64-apple-macos15.0",
                    ROOT / "apps/macos/Native/Notifications.swift",
                    ROOT / "tests/probes/NotificationOrdering.swift",
                    "-o",
                    native,
                ],
                check=True,
                timeout=90,
            )
            subprocess.run([native], check=True, timeout=10)
            with tempfile.TemporaryDirectory(dir="/tmp", prefix="he-") as home:
                check_crash_recovery(app, Path(home))
            with tempfile.TemporaryDirectory(dir="/tmp", prefix="hr-") as folder:
                subprocess.run(
                    [app / SHELL, "rearm"], env=clean_env(Path(folder)), check=True, timeout=40
                )
            with tempfile.TemporaryDirectory(dir="/tmp", prefix="hm-") as folder:
                subprocess.run(
                    [app / SHELL, "smoke"], env=clean_env(Path(folder)), check=True, timeout=45
                )
                support = Path(folder) / "Library/Application Support"
                local = support / "org.hestia.m3a.check/control.head"
                witness = support / "org.hestia.m3a.check.guard/restore.head"
                memory_manifest = Path(str(witness) + ".memory.json")
                require(
                    len(local.read_bytes()) == 32
                    and local.read_bytes() == witness.read_bytes()
                    and not witness.samefile(local)
                    and not witness.is_symlink()
                    and witness.stat().st_mode & 0o077 == 0,
                    "冻结态配置目录外的恢复见证不符",
                )
                require(
                    memory_manifest.is_file()
                    and not memory_manifest.is_symlink()
                    and memory_manifest.stat().st_mode & 0o077 == 0,
                    "冻结态无正文记忆恢复清单不符",
                )
                manifest = json.loads(memory_manifest.read_text(encoding="utf-8"))
                require(
                    isinstance(manifest, dict)
                    and set(manifest) == {"schema", "revisions", "sources"}
                    and type(manifest["schema"]) is int
                    and manifest["schema"] == 1
                    and isinstance(manifest["revisions"], list)
                    and isinstance(manifest["sources"], list)
                    and all(
                        isinstance(row, dict)
                        and set(row)
                        == {"principal", "memory_id", "revision", "deleted", "changed_at"}
                        and isinstance(row["principal"], str)
                        and isinstance(row["memory_id"], str)
                        and type(row["revision"]) is int
                        and type(row["deleted"]) is bool
                        and type(row["changed_at"]) is int
                        for row in manifest["revisions"]
                    )
                    and all(
                        isinstance(row, dict)
                        and set(row) == {"principal", "source_id", "blocked_at"}
                        and isinstance(row["principal"], str)
                        and isinstance(row["source_id"], str)
                        and type(row["blocked_at"]) is int
                        for row in manifest["sources"]
                    ),
                    "冻结态记忆恢复清单格式或隐私字段不符",
                )
                print("M3 frozen: independent restore heads and memory manifest OK", flush=True)
        else:
            print(app, flush=True)


def main() -> None:
    require(sys.platform == "darwin" and platform.machine() == "arm64", "需要 Apple Silicon Mac")
    if len(sys.argv) == 3:
        desktop(Path(sys.argv[1]).absolute(), sys.argv[2])
        return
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
