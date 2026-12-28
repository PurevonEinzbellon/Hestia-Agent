"""Thin local/CI entry points. The launcher needs only Python 3.11+."""

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / ".tools"
PYTHON = ROOT / ".venv/bin/python"
PATCH = (ROOT / ".python-version").read_text().strip()
UV_VERSION = tomllib.loads((ROOT / "tools/versions.toml").read_text())["uv"]
SUITES: dict[str, str] = tomllib.loads((ROOT / "tools/checks.toml").read_text())["suites"]
PLATFORMS = ("macos", "android")


def checked_output(data: bytes) -> bytes:
    if any(marker in data for marker in (b"SYNTHETIC-BODY", b"SYNTHETIC-SECRET")):
        raise ValueError("sensitive_output")
    return data


class EnvironmentProblem(Exception):
    pass


def run(*args: str | Path, env: dict[str, str] | None = None) -> None:
    subprocess.run(args, cwd=ROOT, env=env, check=True)


def uv_binary(install: bool) -> Path:
    local = TOOLS / "uv/bin/uv"
    if install and not local.exists():
        run(
            sys.executable,
            "-IB",
            "-m",
            "pip",
            "--isolated",
            "install",
            "--disable-pip-version-check",
            "--target",
            TOOLS / "uv",
            "--no-deps",
            "--only-binary=:all:",
            f"uv=={UV_VERSION}",
        )
    found = str(local) if local.exists() else shutil.which("uv")
    if not found:
        raise EnvironmentProblem("未找到 uv，请先运行 make install-tools")
    binary = Path(found).absolute()
    version = subprocess.check_output([binary, "--version"], text=True).split()[1]
    if version != UV_VERSION:
        raise EnvironmentProblem(f"uv 版本不符：{version}，要求 {UV_VERSION}")
    return binary


def prepare(target: str) -> Path:
    if target == "doctor":
        print(
            f"项目根：{ROOT}\n必需：uv {UV_VERSION}、CPython {PATCH}、.venv（开发组）", flush=True
        )
        print(
            "macos: arm64、Swift 6、bundle 组；android: JDK 17、Kotlin/JVM 投影、SDK 36 和 Gradle 8.13 App 单测。",
            flush=True,
        )
        print(
            f"Swift: {shutil.which('swiftc') or 'missing'} · bundle: {(ROOT / '.venv-bundle/bin/pyinstaller').exists()} · Kotlin 缓存: {(TOOLS / 'kotlin').is_dir()}",
            flush=True,
        )

    uv = uv_binary(target == "install-tools")
    env = {"PATH": os.environ["PATH"], "UV_CACHE_DIR": str(TOOLS / "cache")}
    if (TOOLS / "python").is_dir() or target == "install-tools":
        env["UV_PYTHON_INSTALL_DIR"] = str(TOOLS / "python")
    if target == "install-tools":
        run(uv, "--no-config", "python", "install", "--no-bin", PATCH, env=env)
        return uv
    lock = ROOT / "uv.lock"
    if not lock.is_file():
        raise EnvironmentProblem("缺少 uv.lock，拒绝自动建锁")
    if target != "bootstrap" and not PYTHON.exists():
        raise EnvironmentProblem("项目环境不存在，请运行 make bootstrap")
    if target != "doctor":
        opts = ("--no-python-downloads", "--python", PATCH)
        try:
            run(uv, "--no-config", "lock", "--check", "--offline", *opts, env=env)
        except subprocess.CalledProcessError as exc:
            raise EnvironmentProblem(
                f"uv.lock 离线核验失败，未改锁。检查 CPython {PATCH} 是否可用、"
                "pyproject.toml 与锁是否漂移。"
            ) from exc
        verify = () if target == "bootstrap" else ("--check", "--offline")
        try:
            run(uv, "--no-config", "sync", "--locked", *verify, *opts, env=env)
        except subprocess.CalledProcessError as exc:
            if target == "bootstrap":
                raise EnvironmentProblem("按锁安装开发依赖失败") from exc
            raise EnvironmentProblem("项目环境与锁不一致，请运行 make bootstrap") from exc
        if target in {
            "bootstrap-macos",
            "check-macos",
            "check-all",
            "build-macos",
            "build-verification",
        }:
            bundle = {**env, "UV_PROJECT_ENVIRONMENT": str(ROOT / ".venv-bundle")}
            verify = () if target == "bootstrap-macos" else ("--check", "--offline")
            try:
                run(
                    uv,
                    "--no-config",
                    "sync",
                    "--locked",
                    "--group",
                    "bundle",
                    *verify,
                    *opts,
                    env=bundle,
                )
            except subprocess.CalledProcessError as exc:
                raise EnvironmentProblem("缺少匹配的打包环境；请运行 make bootstrap-macos") from exc
    print(
        f"uv {UV_VERSION} · uv.lock sha256:{hashlib.sha256(lock.read_bytes()).hexdigest()}",
        flush=True,
    )
    run(PYTHON, "-IB", "scripts/runtime.py", env=env)
    return uv


def check(target: str, uv: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="hestia-check-") as folder:
        env = {
            "PATH": os.pathsep.join((str(PYTHON.parent), "/usr/bin", "/bin")),
            "HOME": folder,
            "TMPDIR": folder,
            "TZ": "UTC",
            "UV_OFFLINE": "1",
            "HESTIA_UV": str(uv),
            "COVERAGE_FILE": f"{folder}/.coverage",
            "HYPOTHESIS_STORAGE_DIRECTORY": f"{folder}/hypothesis",
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
        }

        def execute(module: str, *args: str) -> None:
            if module != "pytest":
                run(PYTHON, "-IB", "-m", module, *args, env=env)
                return
            # Validate the entire stream before exposing even a failing test's traceback.
            result = subprocess.run(
                [PYTHON, "-IB", "-m", module, *args],
                cwd=ROOT,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
            )
            try:
                sys.stdout.buffer.write(checked_output(result.stdout))
                sys.stdout.flush()
            except ValueError:
                raise SystemExit("检查输出包含禁止标记，已阻止输出") from None
            result.check_returncode()

        if target == "run-core":
            execute("hestia_core")
            return
        if target == "probe-macos-window":
            run(PYTHON, "-IB", "scripts/window_probe.py", env=env)
            return
        if target == "format":
            execute("ruff", "format", "src", "scripts", "tests")
            return
        if target in ("check", "check-all"):
            run(PYTHON, "-IB", "scripts/plan.py", env=env)
        if target in ("check", "check-all", "check-core"):
            execute("ruff", "format", "--check", "src", "scripts", "tests")
            execute("ruff", "check", "src", "scripts", "tests")
            execute("mypy")
        paths = [SUITES[target]] if target in SUITES else list(SUITES.values())
        if target == "check-core":
            paths.append(SUITES["check-integration"])
        if target == "probe-ci-fault":
            paths = ["tests/probes/guard_fault.py"]
        print("portable:", *paths, flush=True)
        execute(
            "pytest",
            "-p",
            "pytest_asyncio.plugin",
            "-p",
            "pytest_cov.plugin",
            "-p",
            "_hypothesis_pytestplugin",
            "-p",
            "no:cacheprovider",
            "-q",
            *(
                ["-s"]
                if target
                in (
                    "check-replay",
                    "probe-ci-fault",
                    "check-m1",
                    "check-m2",
                    "check-m3a",
                    "check-m3b",
                    "check-m3c",
                    "check-m3d",
                )
                else []
            ),
            "--tb=short",
            *(["--cov", "--cov-report=term-missing"] if SUITES["check-contracts"] in paths else []),
            *paths,
        )


def platform_check(name: str, uv: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="hestia-platform-") as folder:
        env = {"PATH": "/usr/bin:/bin", "HOME": folder, "TMPDIR": folder, "UV_OFFLINE": "1"}
        if name == "macos":
            run(PYTHON, "-IB", "scripts/macos.py", uv, env=env)
            run(PYTHON, "-IB", "scripts/macos.py", uv, "check", env=env)
        else:
            for key in ("JAVA_HOME_17_X64", "JAVA_HOME"):
                if key in os.environ:
                    env[key] = os.environ[key]
            run(PYTHON, "-IB", "scripts/consumers.py", "android", env=env)


def main(target: str) -> int:
    if target not in (
        *SUITES,
        "check",
        "check-all",
        "run-core",
        "probe-macos-window",
        "probe-ci-fault",
        "format",
        "doctor",
        "install-tools",
        "bootstrap",
        "bootstrap-macos",
        "bootstrap-android",
        "check-macos",
        "check-android",
        "build-macos",
        "build-verification",
        "check-android-app",
        "build-android",
        "install-android",
        "smoke-android",
    ):
        return 2
    if target == "check-all":
        print(
            f"M5 development: portable (uv {UV_VERSION}, CPython {PATCH}); macos (arm64, Swift 6, bundle); android (JDK 17, Kotlin/JVM projection, SDK 36, Gradle 8.13 App tests)",
            flush=True,
        )
    try:
        uv = prepare(target)
        if target == "bootstrap-android":
            run(PYTHON, "-IB", "scripts/consumers.py", "prepare")
    except subprocess.CalledProcessError as exc:
        print(
            f"环境检查失败：{target} 子命令退出码 {exc.returncode}，见 README.md。", file=sys.stderr
        )
        return 2
    except (EnvironmentProblem, OSError) as exc:
        print(f"环境检查失败：{exc}\n请检查工具版本、锁和项目环境。见 README.md。", file=sys.stderr)
        return 2
    if target not in (
        "doctor",
        "install-tools",
        "bootstrap",
        "bootstrap-android",
        "bootstrap-macos",
    ):
        try:
            if target in ("build-macos", "build-verification"):
                run(
                    PYTHON,
                    "-IB",
                    "scripts/macos.py",
                    uv,
                    "app" if target == "build-macos" else "verify",
                )
            elif target in (
                "check-android-app",
                "build-android",
                "install-android",
                "smoke-android",
            ):
                action = {
                    "check-android-app": "test",
                    "build-android": "build",
                    "install-android": "install",
                    "smoke-android": "smoke",
                }[target]
                run(PYTHON, "-IB", "scripts/android.py", action)
            elif target in ("check-macos", "check-android"):
                if target == "check-macos":
                    check("check-replay", uv)
                platform_check(target.removeprefix("check-"), uv)
            else:
                check(target, uv)
                if target == "check-all":
                    for name in PLATFORMS:
                        platform_check(name, uv)
                    run(PYTHON, "-IB", "scripts/android.py", "test-offline")
        except subprocess.CalledProcessError:
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
