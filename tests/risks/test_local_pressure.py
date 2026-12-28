"""E-06: bounded, isolated contention checks. No platform, provider, or throughput claim."""

import asyncio
import sys
from pathlib import Path

import pytest

from hestia_core.bootstrap import open_core
from tests.risks.test_probes import AGENT_STUB
from tests.support.fixtures import ACTOR, CREATE, FakeClock, FakeReceiver

pytestmark = pytest.mark.asyncio


async def test_simultaneous_launch_has_one_durable_owner(tmp_path: Path) -> None:
    contenders: list[asyncio.subprocess.Process] = []

    async def replies() -> list[bytes]:
        return await asyncio.gather(*(p.stdout.readline() for p in contenders if p.stdout))

    try:
        async with asyncio.timeout(30):
            for _ in range(6):
                contenders.append(
                    await asyncio.create_subprocess_exec(
                        sys.executable,
                        "-IB",
                        AGENT_STUB,
                        "--compete",
                        cwd=tmp_path,
                        env={
                            "PATH": "/usr/bin:/bin",
                            "HOME": str(tmp_path),
                            "TMPDIR": str(tmp_path),
                        },
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                )
            assert await replies() == [b"ready\n"] * 6
            for proc in contenders:
                assert proc.stdin is not None
                proc.stdin.write(b"start\n")
            assert sorted(await replies()) == [b"busy\n"] * 5 + [b"owned\n"]
            with pytest.raises(RuntimeError, match="profile_in_use"):
                async with open_core(tmp_path, clock=FakeClock(), receiver=FakeReceiver()):
                    pytest.fail("second writer opened while winner was holding the profile")
    finally:
        for proc in contenders:
            if proc.stdin:
                proc.stdin.close()
        try:
            async with asyncio.timeout(15):
                outputs = await asyncio.gather(*(p.communicate() for p in contenders))
        finally:
            for proc in contenders:
                if proc.returncode is None:
                    proc.kill()
                await proc.wait()
    assert outputs == [(b"", b"")] * 6
    assert all(p.returncode == 0 for p in contenders)

    # Exceed the writer's 64 outstanding slots and reopen with the same keys.
    sink = FakeReceiver()
    async with open_core(tmp_path, clock=FakeClock(), receiver=sink) as core:
        results = await asyncio.gather(*(core.handle(ACTOR, CREATE) for _ in range(96)))
        assert all(result == results[0] for result in results)
        assert len(results[0].receipts) == 1
    async with open_core(tmp_path, clock=FakeClock(), receiver=sink) as reopened:
        assert await reopened.handle(ACTOR, CREATE) == results[0]
    assert not sink.received
