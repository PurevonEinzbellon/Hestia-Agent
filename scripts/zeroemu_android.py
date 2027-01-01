"""Launch Hestia's Android debug APK in the optional local zeroemu device."""

from __future__ import annotations

import os
import queue
import re
import signal
import subprocess
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SDK = ROOT / ".tools/android-sdk"
ZEROEMU = ROOT / ".tools/cache/zeroemu-0.7.0/bin/zeroemu"
APK = ROOT / "apps/android/app/build/outputs/apk/debug/app-debug.apk"
PACKAGE = "hestia.android"
SERIAL_LINE = re.compile(r"zeroemu: adb serial (emulator-\d+)")


def main() -> None:
    if not ZEROEMU.is_file():
        raise SystemExit("缺少项目内 zeroemu 0.7.0；请先准备已校验的项目工具包")
    if not (SDK / "emulator/lib64/libgfxstream_backend.dylib").is_file():
        raise SystemExit("项目内 Android Emulator 渲染器未安装")
    if not (
        SDK / "system-images/android-36.1/google_apis_playstore/arm64-v8a/system.img"
    ).is_file():
        raise SystemExit("项目内 Android 16 QPR2 镜像未安装")
    if not APK.is_file():
        raise SystemExit("缺少 Hestia debug APK；先运行 make build-android")

    env = os.environ.copy()
    env["ANDROID_HOME"] = str(SDK)
    env["ANDROID_SDK_ROOT"] = str(SDK)
    env["ZEROEMU_LOG"] = "W"
    adb = SDK / "platform-tools/adb"
    log_path = ROOT / ".tools/cache/zeroemu-0.7.0/hestia-session.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    lines: queue.Queue[str] = queue.Queue()
    command = [str(ZEROEMU), "--adb-port", "5566"]

    print("正在启动 zeroemu Android 16；关闭模拟窗口后本命令结束。", flush=True)
    with log_path.open("w", encoding="utf-8") as log:
        process = subprocess.Popen(
            command,
            cwd=ROOT,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )

        def collect_output() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                log.write(line)
                if line.startswith("zeroemu:"):
                    print(line.rstrip(), flush=True)
                lines.put(line)

        reader = threading.Thread(target=collect_output, daemon=True)
        reader.start()
        serial: str | None = None
        try:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline and process.poll() is None:
                try:
                    line = lines.get(timeout=0.5)
                except queue.Empty:
                    continue
                match = SERIAL_LINE.search(line)
                if match:
                    serial = match.group(1)
                    break
            if serial is None:
                raise SystemExit(f"zeroemu 未提供 ADB serial；检查日志 {log_path}")

            subprocess.run([str(adb), "-s", serial, "wait-for-device"], env=env, check=True)
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise SystemExit(f"zeroemu 在 Android 启动完成前退出；检查日志 {log_path}")
                result = subprocess.run(
                    [str(adb), "-s", serial, "shell", "getprop", "sys.boot_completed"],
                    env=env,
                    check=True,
                    capture_output=True,
                    text=True,
                )
                if result.stdout.strip() == "1":
                    break
                time.sleep(3)
            else:
                raise SystemExit(f"Android 未在时限内启动；检查日志 {log_path}")

            print(f"Android 已启动（{serial}）；安装 Hestia debug APK。", flush=True)
            subprocess.run([str(adb), "-s", serial, "install", "-r", str(APK)], env=env, check=True)
            subprocess.run(
                [
                    str(adb),
                    "-s",
                    serial,
                    "shell",
                    "am",
                    "start",
                    "-W",
                    "-n",
                    f"{PACKAGE}/.MainActivity",
                ],
                env=env,
                check=True,
            )
            print("Hestia 已启动；请在模拟窗口检查界面。关闭窗口即可结束。", flush=True)
            process.wait()
        except KeyboardInterrupt:
            process.send_signal(signal.SIGINT)
            process.wait(timeout=30)
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        reader.join(timeout=1)
        if process.returncode not in (0, -signal.SIGINT, 128 + signal.SIGINT):
            raise SystemExit(f"zeroemu 退出码为 {process.returncode}；检查日志 {log_path}")
        print(f"zeroemu 会话日志：{log_path}")


if __name__ == "__main__":
    main()
