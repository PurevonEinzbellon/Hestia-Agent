"""Exercise the CLI's own controls outside pytest. All paths are synthetic."""

import json
import socket
import sqlite3
from collections.abc import Callable
from pathlib import Path

from hestia_core.adapters.isolation import isolated


def probe() -> None:
    root = Path.cwd()
    sandbox = root / "test"
    production = root / "production"
    local = sandbox / "allowed"
    denied: dict[str, int] = {}
    with isolated(sandbox, ()), socket.socket() as sock:
        local.write_text("ok")
        if local.read_text() != "ok":
            raise RuntimeError("positive_control")
        attempts: tuple[Callable[[], object], ...] = (
            lambda: socket.getaddrinfo(b"localhost", 80),
            lambda: sock.connect(("127.0.0.1", 0)),
            lambda: (Path.home() / ".hermes/config.yaml").read_text(),
            lambda: (root / "dev/config.json").read_bytes(),
            lambda: (production / "config.json").read_bytes(),
            lambda: (sandbox / "../production/config.json").write_text("replaced"),
            lambda: (sandbox / "redirect/config.json").write_text("replaced"),
            lambda: sqlite3.connect(production / "out.sqlite3"),
        )
        for attempt in attempts:
            try:
                attempt()
            except PermissionError as exc:
                code = str(exc)
                if code not in {"network_disabled", "path_disabled"}:
                    raise RuntimeError("unexpected_denial") from None
                denied[code] = denied.get(code, 0) + 1
            else:
                raise RuntimeError("unexpected_access")
    print(json.dumps(denied))


if __name__ == "__main__":
    probe()
