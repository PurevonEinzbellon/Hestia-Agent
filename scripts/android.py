"""Build and exercise the M5 Android slice without changing global toolchains."""

import hashlib
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "apps/android"
APK = ANDROID / "app/build/outputs/apk/debug/app-debug.apk"
LOCAL_JDK = ROOT / ".tools/kotlin/jdk-17.0.19+10/Contents/Home"
LOCAL_SDK = ROOT / ".tools/android-sdk"
PACKAGE = "hestia.android"
RESULTS = ANDROID / "app/build/test-results/testDebugUnitTest"
REQUIRED = {"HandoffSnapshotTest", "LanClientTest", "PairingFlowTest", "ReconciliationTest"}


def tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise SystemExit(f"缺少 {name}；先准备 Android SDK 或检查 PATH")
    return found


def environment() -> dict[str, str]:
    env = os.environ.copy()
    java_home = env.get("JAVA_HOME_17_X64") or env.get("JAVA_HOME")
    if not java_home and LOCAL_JDK.is_dir():
        java_home = str(LOCAL_JDK)
    if not java_home:
        raise SystemExit("缺少 JDK 17；请设置 JAVA_HOME_17_X64 或 JAVA_HOME")
    sdk = env.get("ANDROID_SDK_ROOT") or env.get("ANDROID_HOME")
    if not sdk and LOCAL_SDK.is_dir():
        sdk = str(LOCAL_SDK)
    if not sdk:
        raise SystemExit("缺少 Android SDK；请设置 ANDROID_SDK_ROOT 或运行本地 SDK 准备")
    env["JAVA_HOME"] = java_home
    env["ANDROID_SDK_ROOT"] = sdk
    env["ANDROID_HOME"] = sdk
    env["PATH"] = os.pathsep.join(
        (str(Path(java_home) / "bin"), str(Path(sdk) / "platform-tools"), env["PATH"])
    )
    return env


def offline_gradle(env: dict[str, str]) -> Path:
    # --offline is a Gradle flag, not a wrapper flag; a cold wrapper would
    # still download its distribution before Gradle could read the option.
    cache = Path(env.get("GRADLE_USER_HOME", Path.home() / ".gradle"))
    dists = cache / "wrapper/dists/gradle-8.13-bin"
    for path in sorted(dists.glob("*/gradle-8.13/bin/gradle")):
        if (path.parents[2] / "gradle-8.13-bin.zip.ok").is_file() and path.is_file():
            return path
    raise SystemExit("缺少 Gradle Wrapper 8.13 缓存；先运行 make check-android-app")


def report_stamp(path: Path) -> tuple[int, int, int]:
    stat = path.stat()
    return stat.st_ino, stat.st_mtime_ns, stat.st_ctime_ns


def test_evidence(folder: Path, previous: dict[Path, tuple[int, int, int]] | None = None) -> str:
    passed: set[str] = set()
    suites: set[str] = set()
    for path in folder.glob("TEST-*.xml"):
        # A NO-SOURCE or disabled task may leave an older green XML in place.
        if previous is not None and previous.get(path) == report_stamp(path):
            raise ValueError("stale_android_result")
        root = ET.parse(path).getroot()
        cases = root.findall("testcase")
        if (
            root.tag != "testsuite"
            or root.get("name") in suites
            or any(root.get(name) != "0" for name in ("failures", "errors", "skipped"))
            or not cases
            or root.get("tests") != str(len(cases))
        ):
            raise ValueError("invalid_android_result")
        for case in cases:
            name = case.attrib["classname"] + "." + case.attrib["name"]
            if (
                name in passed
                or case.get("classname") != root.get("name")
                or any(case.find(child) is not None for child in ("failure", "error", "skipped"))
            ):
                raise ValueError("invalid_android_case")
            passed.add(name)
        suites.add(root.attrib["name"])
    if not {f"{PACKAGE}.{name}" for name in REQUIRED} <= suites:
        raise ValueError("missing_android_tests")
    digest = hashlib.sha256("\n".join(sorted(passed)).encode()).hexdigest()
    return f"android-app: {len(passed)} JVM tests passed sha256={digest} (no device)"


def gradle(env: dict[str, str], *tasks: str, offline: bool = False) -> None:
    wrapper = ANDROID / "gradlew"
    if not wrapper.is_file():
        raise SystemExit("缺少 apps/android/gradlew；先生成并评审 Gradle Wrapper")
    binary = offline_gradle(env) if offline else wrapper
    options = ["--offline"] if offline else []
    previous = {path: report_stamp(path) for path in RESULTS.glob("TEST-*.xml")}
    subprocess.run(
        [str(binary), "--no-daemon", "--rerun-tasks", "--no-build-cache", *options, *tasks],
        cwd=ANDROID,
        env=env,
        check=True,
    )
    if ":app:testDebugUnitTest" in tasks:
        print(test_evidence(RESULTS, previous), flush=True)


def install(env: dict[str, str]) -> None:
    if not APK.is_file():
        gradle(env, ":app:testDebugUnitTest", ":app:assembleDebug")
    subprocess.run([tool("adb"), "install", "-r", str(APK)], cwd=ROOT, env=env, check=True)


def smoke(env: dict[str, str]) -> None:
    install(env)
    adb = tool("adb")
    subprocess.run([adb, "shell", "am", "force-stop", PACKAGE], cwd=ROOT, env=env, check=True)
    subprocess.run(
        [adb, "shell", "am", "start", "-n", f"{PACKAGE}/.MainActivity"],
        cwd=ROOT,
        env=env,
        check=True,
    )
    result = subprocess.run(
        [adb, "shell", "dumpsys", "activity", "activities"],
        cwd=ROOT,
        env=env,
        check=True,
        text=True,
        capture_output=True,
    )
    if f"{PACKAGE}/.MainActivity" not in result.stdout:
        raise SystemExit("Android 启动探针未看到 MainActivity resumed")
    print(f"android smoke: {PACKAGE}/.MainActivity resumed; APK={APK}")


def probe_readiness(env: dict[str, str]) -> None:
    adb = tool("adb")
    test_package = PACKAGE + ".test"
    runner = ANDROID / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
    existing = subprocess.check_output(
        [adb, "shell", "pm", "list", "packages", test_package], env=env, text=True
    ).splitlines()
    gradle(env, ":app:assembleDebugAndroidTest")
    install(env)
    subprocess.run([adb, "install", "-r", "-t", str(runner)], env=env, check=True)
    try:
        for test_class in ("M5dReadinessTest", "M5dChannelTest"):
            subprocess.run(
                [
                    adb,
                    "shell",
                    "am",
                    "instrument",
                    "-w",
                    "-e",
                    "class",
                    "hestia.android." + test_class,
                    f"{test_package}/androidx.test.runner.AndroidJUnitRunner",
                ],
                cwd=ROOT,
                env=env,
                check=True,
            )
    finally:
        if "package:" + test_package not in existing:
            subprocess.run([adb, "uninstall", test_package], env=env, check=True)


def probe_m5d_notification_state(env: dict[str, str]) -> None:
    """Read only active notifications posted by Hestia's isolated M5D channel."""
    adb = tool("adb")
    test_package = PACKAGE + ".test"
    runner = ANDROID / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
    existing = subprocess.check_output(
        [adb, "shell", "pm", "list", "packages", test_package], env=env, text=True
    ).splitlines()
    gradle(env, ":app:assembleDebugAndroidTest")
    install(env)
    subprocess.run([adb, "install", "-r", "-t", str(runner)], env=env, check=True)
    try:
        subprocess.run(
            [
                adb,
                "shell",
                "am",
                "instrument",
                "-w",
                "-e",
                "class",
                "hestia.android.M5dNotificationStateTest",
                f"{test_package}/androidx.test.runner.AndroidJUnitRunner",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
    finally:
        if "package:" + test_package not in existing:
            subprocess.run([adb, "uninstall", test_package], env=env, check=True)


def probe_m5d_alarm_delivery(env: dict[str, str]) -> None:
    """Exercise the system alarm receiver using a temporary, restored checkpoint."""
    adb = tool("adb")
    test_package = PACKAGE + ".test"
    runner = ANDROID / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
    existing = subprocess.check_output(
        [adb, "shell", "pm", "list", "packages", test_package], env=env, text=True
    ).splitlines()
    gradle(env, ":app:assembleDebug", ":app:assembleDebugAndroidTest")
    install(env)
    subprocess.run([adb, "install", "-r", "-t", str(runner)], env=env, check=True)
    try:
        subprocess.run(
            [
                adb,
                "shell",
                "am",
                "instrument",
                "-w",
                "-e",
                "class",
                "hestia.android.M5dAlarmDeliveryTest",
                f"{test_package}/androidx.test.runner.AndroidJUnitRunner",
            ],
            cwd=ROOT,
            env=env,
            check=True,
        )
    finally:
        if "package:" + test_package not in existing:
            subprocess.run([adb, "uninstall", test_package], env=env, check=True)


def probe_device(env: dict[str, str], action: str) -> None:
    adb = tool("adb")
    test_package = PACKAGE + ".test"
    runner = ANDROID / "app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk"
    existing = subprocess.check_output(
        [adb, "shell", "pm", "list", "packages", test_package], env=env, text=True
    ).splitlines()
    gradle(env, ":app:testDebugUnitTest", ":app:assembleDebug", ":app:assembleDebugAndroidTest")
    install(env)
    subprocess.run([adb, "install", "-r", "-t", str(runner)], env=env, check=True)
    try:
        print("probe APK sha256=" + hashlib.sha256(APK.read_bytes()).hexdigest(), flush=True)
        subprocess.run(
            [ROOT / ".venv/bin/python", "-IB", ROOT / "scripts/m5b_probe.py", action],
            cwd=ROOT,
            env=env,
            check=True,
        )
    finally:
        if "package:" + test_package not in existing:
            subprocess.run([adb, "uninstall", test_package], env=env, check=True)


def main(action: str) -> None:
    env = environment()
    if action in ("test", "test-offline"):
        gradle(env, ":app:testDebugUnitTest", offline=action == "test-offline")
    elif action == "build":
        gradle(env, ":app:testDebugUnitTest", ":app:assembleDebug")
        print(f"android build: {APK}")
    elif action == "install":
        install(env)
        print(f"android install: {PACKAGE}")
    elif action == "smoke":
        smoke(env)
    elif action in ("probe-m5b", "probe-m5c"):
        probe_device(env, action)
    elif action == "probe-m5d-readiness":
        probe_readiness(env)
    elif action == "probe-m5d-notification-state":
        probe_m5d_notification_state(env)
    elif action == "probe-m5d-alarm-delivery":
        probe_m5d_alarm_delivery(env)
    else:
        raise SystemExit(f"unknown Android action: {action}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit(
            "usage: android.py test|test-offline|build|install|smoke|probe-m5b|probe-m5c|probe-m5d-readiness|probe-m5d-notification-state|probe-m5d-alarm-delivery"
        )
    main(sys.argv[1])
