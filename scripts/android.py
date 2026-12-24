"""Build and exercise the M5 Android slice without changing global toolchains."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "apps/android"
APK = ANDROID / "app/build/outputs/apk/debug/app-debug.apk"
LOCAL_JDK = ROOT / ".tools/kotlin/jdk-17.0.19+10/Contents/Home"
LOCAL_SDK = ROOT / ".tools/android-sdk"
PACKAGE = "hestia.android"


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


def gradle(env: dict[str, str], *tasks: str) -> None:
    wrapper = ANDROID / "gradlew"
    if not wrapper.is_file():
        raise SystemExit("缺少 apps/android/gradlew；先生成并评审 Gradle Wrapper")
    subprocess.run([str(wrapper), "--no-daemon", *tasks], cwd=ANDROID, env=env, check=True)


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


def main(action: str) -> None:
    env = environment()
    if action == "test":
        gradle(env, ":app:testDebugUnitTest")
    elif action == "build":
        gradle(env, ":app:testDebugUnitTest", ":app:assembleDebug")
        print(f"android build: {APK}")
    elif action == "install":
        install(env)
        print(f"android install: {PACKAGE}")
    elif action == "smoke":
        smoke(env)
    else:
        raise SystemExit(f"unknown Android action: {action}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: android.py test|build|install|smoke")
    main(sys.argv[1])
