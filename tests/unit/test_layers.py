"""Catch static reverse imports, including relative and from-package imports."""

import ast
from importlib.util import resolve_name
from pathlib import Path

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "src/hestia_core"


def imports(source: str, package: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            names.update(item.name for item in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = resolve_name("." * node.level + (node.module or ""), package)
            names.update(f"{base}.{item.name}" for item in node.names)
    return names


def test_import_direction() -> None:
    sources = list(PACKAGE.rglob("*.py"))
    assert sources
    for path in sources:
        relative = path.relative_to(PACKAGE)
        package = ".".join(("hestia_core", *relative.parent.parts))
        forbidden = ["tests"]
        if relative.parts[0] in {"application", "domain"}:
            forbidden.extend(["hestia_core.adapters", "hestia_core.bootstrap", "sqlite3", "socket"])
        if relative.parts[0] == "domain":
            forbidden.extend(["hestia_core.application", "os", "time", "asyncio"])
        for name in imports(path.read_text(), package):
            assert not any(name == f or name.startswith(f + ".") for f in forbidden), (
                relative,
                name,
            )


@pytest.mark.parametrize(
    "source",
    [
        "from ..adapters import contracts",
        "from hestia_core import adapters",
        "import hestia_core.adapters.contracts as wire",
    ],
)
def test_detect_reverse_import(source: str) -> None:
    assert any(n.startswith("hestia_core.adapters") for n in imports(source, "hestia_core.domain"))
