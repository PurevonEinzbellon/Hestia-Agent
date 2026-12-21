"""Report the interpreter, linked SQLite and direct dependencies without importing packages."""

import platform
import sqlite3
import sys
import sysconfig
import tomllib
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


def main() -> None:
    root = Path(__file__).resolve().parents[1]
    patch = (root / ".python-version").read_text().strip()
    tools = tomllib.loads((root / "tools/versions.toml").read_text())
    project = tomllib.loads((root / "pyproject.toml").read_text())
    gil_build = not sysconfig.get_config_var("Py_GIL_DISABLED")
    print(
        f"{platform.python_implementation()} {platform.python_version()} GIL={gil_build} · SQLite {sqlite3.sqlite_version}"
    )
    if (
        Path(sys.prefix) != root / ".venv"
        or sys.implementation.name != "cpython"
        or platform.python_version() != patch
        or not gil_build
    ):
        sys.exit("解释器或项目环境不符合要求")
    if sqlite3.sqlite_version_info < tuple(map(int, tools["sqlite_min"].split("."))):
        sys.exit("运行时 SQLite 低于本项目基线")
    if (
        "include-system-site-packages = false"
        not in (root / ".venv/pyvenv.cfg").read_text().splitlines()
    ):
        sys.exit("项目环境未隔离全局包")
    mismatched = False
    for pin in project["project"]["dependencies"] + project["dependency-groups"]["dev"]:
        package, expected = pin.split("==")
        try:
            actual = version(package)
        except PackageNotFoundError:
            actual = "missing"
        print(f"{package} {actual}")
        mismatched |= actual != expected
    if mismatched:
        sys.exit("开发依赖与声明不一致")


if __name__ == "__main__":
    main()
