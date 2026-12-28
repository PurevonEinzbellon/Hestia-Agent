"""G12/G14: independently prepare two exports of HEAD, compare, then remove only these exports."""

import hashlib
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PREPARE = (
    "install-tools",
    "bootstrap",
    "bootstrap-macos",
    "bootstrap-android",
    "check-android-app",
)


def evidence(output: str) -> tuple[str, ...]:
    """Retain no paths, timings, random identifiers, raw diagnostics or private data."""
    facts = []
    for pattern in (
        r"uv \S+ · uv\.lock sha256:[a-f0-9]{64}",
        r"CPython [0-9.]+ GIL=True · SQLite [0-9.]+",
        r"HESTIA_SEMANTICS passed=[1-9]\d* sha256=[a-f0-9]{64}",
        r"source / nested x2: blocked, handoffs=0, effect=None",
        r"source / nested x2: submitted, handoffs=1, effect=effect_unknown",
        r"macos: [1-9]\d* projection checks passed \(read model only\)",
        r"android: [1-9]\d* projection checks passed \(read model only\)",
        r"android-app: [1-9]\d* JVM tests passed sha256=[a-f0-9]{64} \(no device\)",
    ):
        matches = re.findall(pattern + r"(?=\n|$)", output)
        if len(matches) != 1:
            raise ValueError("missing_or_duplicate_evidence")
        facts.append(matches[0])
    return tuple(facts)


@contextmanager
def disposable(parent: Path) -> Generator[Path]:
    """Never take a caller-specified directory as a cleanup target."""
    with tempfile.TemporaryDirectory(prefix="isolated check ", dir=parent) as tmp:
        yield Path(tmp)
    if Path(tmp).exists():
        raise RuntimeError("cleanup_incomplete")


def verify_once(folder: Path, commit: str) -> tuple[str, ...]:
    checkout = folder / "source"
    home = folder / "home"
    temp = folder / "temp"
    for path in (checkout, home, temp):
        path.mkdir(mode=0o700)
    env = {
        "HOME": str(home),
        "GRADLE_USER_HOME": str(home / ".gradle"),
        "ANDROID_USER_HOME": str(home / ".android"),
        "ANDROID_SDK_ROOT": os.getenv("ANDROID_SDK_ROOT")
        or os.getenv("ANDROID_HOME")
        or str(ROOT / ".tools/android-sdk"),
        "TMPDIR": str(temp),
        "PATH": os.pathsep.join((str(Path(sys.executable).parent), "/usr/bin", "/bin")),
    }
    archive = subprocess.check_output(["git", "archive", "--format=tar", commit], cwd=ROOT, env=env)
    subprocess.run(["tar", "-xf", "-"], input=archive, cwd=checkout, env=env, check=True)
    lock = checkout / "uv.lock"
    original = lock.read_bytes()

    def run(target: str) -> str:
        print(f"  {target}", flush=True)
        result = subprocess.run(
            ["make", target], cwd=checkout, env=env, capture_output=True, timeout=900
        )
        if result.returncode:
            sys.exit(f"隔离检查失败：{target}（退出码 {result.returncode}），请单独复查对应目标")
        if lock.read_bytes() != original:
            sys.exit("锁文件被改写")
        return result.stdout.decode()

    for target in PREPARE:
        run(target)
    env["UV_OFFLINE"] = "1"
    facts = evidence(run("check-all"))
    if not facts[0].endswith(hashlib.sha256(original).hexdigest()):
        sys.exit("运行时锁摘要不符")
    return facts


def main() -> None:
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all"], cwd=ROOT):
        sys.exit("仅验证已提交的干净基线，未提交内容不会进入 git archive")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(f"HEAD {commit}", flush=True)
    runs = []
    with tempfile.TemporaryDirectory(prefix="hestia-verify-") as tmp:
        parent = Path(tmp)
        # Only synthetic siblings: actual user and developer directories are never inputs.
        for profile in ("dev", "production"):
            (parent / profile).mkdir()
            (parent / profile / "sentinel").write_text(profile)
        for index in (1, 2):
            print(f"Export {index}/2", flush=True)
            with disposable(parent) as folder:
                facts = verify_once(folder, commit)
            for profile in ("dev", "production"):
                if (parent / profile / "sentinel").read_text() != profile:
                    sys.exit("隔离外哨兵被改写")
            print(*facts, sep="\n", flush=True)
            runs.append(facts)
    if runs[0] != runs[1]:
        sys.exit("隔离运行的语义结果不一致")
    print("G12/G14: identical results, 2 exports removed, synthetic siblings unchanged")


if __name__ == "__main__":
    main()
