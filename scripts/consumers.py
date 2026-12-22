"""Shared, black-box read projections; command-line Swift and Kotlin/JVM only."""

import base64
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from collections.abc import Iterator
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CACHE = ROOT / ".tools/kotlin"
ASSETS: dict[str, dict[str, str]] = tomllib.loads((ROOT / "tools/kotlin.toml").read_text())
EXAMPLES = ROOT / "contracts/examples/v1"
MAC_ARM = sys.platform == "darwin" and platform.machine() == "arm64"
JDK = CACHE / "jdk-17.0.19+10/Contents/Home"
LABELS = {
    "pending": "待传输",
    "received": "已收到",
    "accepted": "已接下",
    "registered": "已登记",
    "unknown": "效果待核",
    "completed": "效果已确认",
}


def cases(client: str) -> Iterator[tuple[str, bytes, str]]:
    pairs = json.loads((EXAMPLES / "projections.json").read_bytes())
    index = ["macos", "android"].index(client)
    for name, label in LABELS.items():
        yield name, json.dumps(pairs[name][index], indent=2).encode(), label + "|有一条更新"
    # Effect evidence does not require a device registration.
    direct = pairs["unknown"][index].copy()
    del direct["registration_status"]
    yield "direct", json.dumps(direct).encode(), "效果待核|有一条更新"
    for case in json.loads((EXAMPLES / "invalid.json").read_bytes()):
        if case.get("message", {}).get("kind") == "status_projection":
            body = {**case["message"], "client": client}
            yield case["id"], json.dumps(body).encode(), "rejected"

    base = pairs["received"][index]
    yield (
        "opaque-id",
        json.dumps({**base, "request_id": "SYNTHETIC-BODY"}).encode(),
        "已收到|有一条更新",
    )
    changes: dict[str, dict[str, object]] = {
        "version": {"protocol_version": 2},
        "boolean": {"protocol_version": True},
        "fraction": {"protocol_version": 1.0},
        "string": {"protocol_version": "1"},
        "wrong-client": {"client": pairs["received"][1 - index]["client"]},
        "command": {"kind": "cancel_request"},
        "unknown": {"transfer_status": "sent"},
        "empty": {"request_id": ""},
        "overflow": {"request_id": "a" * 129},
        "invalid-id": {"request_id": "a\n"},
        "null": {"acceptance_status": None},
        "private": {"body": "SYNTHETIC-BODY", "token": "SYNTHETIC-SECRET"},
        "unbound": {"registration_status": "registered"},
        "unaccepted": {"effect_status": "completed"},
        "future": {"acceptance_status": "accepted", "effect_status": "failed"},
    }
    for key, change in changes.items():
        yield "invalid-" + key, json.dumps({**base, **change}).encode(), "rejected"
    raw = json.dumps(base).encode()
    yield "duplicate", raw.replace(b"{", b'{"protocol_\\u0076ersion":1,'), "rejected"
    yield "truncated", raw[:-1], "rejected"
    yield "utf8", raw.replace(b"request-01", b"\xff"), "rejected"
    yield (
        "missing",
        json.dumps({k: v for k, v in base.items() if k != "request_id"}).encode(),
        "rejected",
    )


def asset(name: str, *, fetch: bool = False) -> Path:
    spec = ASSETS[name]
    path = CACHE / spec["url"].rsplit("/", 1)[1]
    if not path.is_file() and fetch:
        CACHE.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=CACHE) as download:
            subprocess.run(
                [
                    "curl",
                    "-q",
                    "-fsSL",
                    "--proto",
                    "=https",
                    "--retry",
                    "2",
                    "--max-time",
                    "300",
                    spec["url"],
                ],
                stdout=download,
                check=True,
            )
            download.seek(0)
            if hashlib.file_digest(download, "sha256").hexdigest() != spec["sha256"]:
                sys.exit(f"{name} SHA-256 不符")
            shutil.copyfile(download.name, path)
    if not path.is_file():
        sys.exit(f"缺少 {name}；请运行 make bootstrap-android")
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != spec["sha256"]:
            sys.exit(f"{name} SHA-256 不符")
    return path


def prepare() -> None:
    for name in ("compiler", "core", "json"):
        asset(name, fetch=True)
    if MAC_ARM and not JDK.is_dir():
        archive = asset("mac_arm_jdk", fetch=True)
        subprocess.run(["tar", "-xzf", archive, "-C", CACHE], check=True)


def java17() -> Path:
    home = os.getenv("JAVA_HOME_17_X64") or os.getenv("JAVA_HOME")
    java = (
        JDK / "bin/java" if MAC_ARM else Path(home) / "bin/java" if home else Path("/usr/bin/java")
    )
    if not java.exists():
        sys.exit("需要 JDK 17；请检查 JAVA_HOME 或运行 make bootstrap-android")
    version = subprocess.check_output([java, "-version"], stderr=subprocess.STDOUT, text=True)
    if 'version "17.' not in version:
        sys.exit("Kotlin 探针需要 JDK 17")
    print(version.splitlines()[0], flush=True)
    return java


def kotlin(folder: Path, env: dict[str, str]) -> list[str | Path]:
    java = java17()
    with zipfile.ZipFile(asset("compiler")) as archive:
        archive.extractall(folder)
    lib = folder / "kotlinc/lib"
    output = folder / "probe.jar"
    runtime = os.pathsep.join(map(str, [lib / "kotlin-stdlib.jar", asset("core"), asset("json")]))
    jvm = [
        str(java),
        "-Dfile.encoding=UTF-8",
        f"-Duser.home={folder}",
        f"-Djava.io.tmpdir={folder}",
    ]
    subprocess.run(
        [
            *jvm,
            "-cp",
            lib / "*",
            "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler",
            "-version",
            "-Werror",
            "-no-stdlib",
            "-no-reflect",
            "-jvm-target",
            "17",
            f"-Xplugin={lib}/kotlinx-serialization-compiler-plugin.jar",
            "-classpath",
            runtime,
            "-d",
            output,
            ROOT / "apps/android/probe/Projection.kt",
        ],
        cwd=folder,
        env=env,
        check=True,
        timeout=120,
    )
    return [*jvm, "-cp", f"{output}{os.pathsep}{runtime}", "hestia.probe.ProjectionKt"]


def verify(client: str) -> None:
    with tempfile.TemporaryDirectory(prefix="consumer probe ") as tmp:
        folder = Path(tmp)
        env = {"HOME": tmp, "TMPDIR": tmp, "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8"}
        command: list[str | Path]
        if client == "macos":
            command = [Path(sys.argv[2]).resolve(), "--projections"]
        else:
            command = kotlin(folder, env)
        checks = list(cases(client))
        # Preserve arbitrary bytes (including invalid UTF-8) without passing content
        # or user-controlled file paths in argv. This is a test harness, not IPC.
        payload = b"".join(base64.b64encode(raw) + b"\n" for _, raw, _ in checks)
        result = subprocess.run(
            command, input=payload, capture_output=True, env=env, cwd=folder, timeout=30
        )
        # Never forward raw process output or fixture data to a log or artifact.
        lines = result.stdout.splitlines()
        if result.returncode or result.stderr or len(lines) != len(checks):
            sys.exit(f"{client} consumer failed or emitted unexpected diagnostics")
        for (case, _, expected), line in zip(checks, lines, strict=True):
            if line != expected.encode():
                sys.exit(f"{client} projection mismatch: {case}")
        print(f"{client}: {len(checks)} projection checks passed (read model only)")


if __name__ == "__main__":
    if sys.argv[1] == "prepare":
        prepare()
    elif sys.argv[1] in ("macos", "android"):
        verify(sys.argv[1])
    else:
        sys.exit(2)
