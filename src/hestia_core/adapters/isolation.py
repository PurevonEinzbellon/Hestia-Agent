"""Additional tripwires for the synthetic CLI. Not an OS sandbox for arbitrary code."""

import os
import sys
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

NETWORK = frozenset(
    {
        "socket.connect",
        "socket.bind",
        "socket.getaddrinfo",
        "socket.getnameinfo",
        "socket.gethostbyname",
        "socket.gethostbyaddr",
        "socket.sendto",
        "socket.sendmsg",
    }
)


@contextmanager
def isolated(directory: Path, resources: tuple[Path, ...]) -> Generator[None]:
    """For a single-use probe process. Do not install in a shared application server."""
    root = directory.resolve(strict=True)
    readable = {path.resolve(strict=True) for path in resources}
    active = True

    def require_local(path: object, *, read_only: bool = False) -> None:
        if not isinstance(path, str | bytes | Path):
            raise PermissionError("path_disabled")
        resolved = Path(os.fsdecode(path)).resolve()
        if resolved.is_relative_to(root) or (read_only and resolved in readable):
            return
        raise PermissionError("path_disabled")

    def guard(event: str, args: tuple[object, ...]) -> None:
        if not active:
            return
        if event in NETWORK:
            raise PermissionError("network_disabled")
        if event in {
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.posix_spawn",
            "os.symlink",
            "os.link",
            "os.rename",
            "os.chdir",
        }:
            raise PermissionError("operation_disabled")
        if event == "open" and not isinstance(args[0], int):
            flags = args[2]
            writes = os.O_WRONLY | os.O_RDWR | os.O_TRUNC | os.O_CREAT | os.O_APPEND
            require_local(args[0], read_only=isinstance(flags, int) and not flags & writes)
        elif event in {
            "sqlite3.connect",
            "os.remove",
            "os.rmdir",
            "os.mkdir",
            "os.truncate",
            "os.listdir",
            "os.scandir",
            "os.chmod",
        }:
            require_local(args[0])

    sys.addaudithook(guard)
    try:
        yield
    finally:
        active = False
