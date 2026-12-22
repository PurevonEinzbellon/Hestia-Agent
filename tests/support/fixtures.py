"""Synthetic identities, separate clocks, and an observable delayed receiver."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

from hestia_core.domain.control import Delivery, Message, Session

EXAMPLES = Path(__file__).resolve().parents[2] / "contracts/examples/v1"
VALID: dict[str, Message] = json.loads((EXAMPLES / "valid.json").read_text())
SCOPED: dict[str, Message] = json.loads((EXAMPLES / "scoped.json").read_text())
START = datetime(2026, 12, 22, 8, 6, tzinfo=timezone(timedelta(hours=8))).astimezone(UTC)
ACTOR = Session("actor-a", "session-a", START + timedelta(hours=1))


def wire(message: Message, **changes: object) -> bytes:
    return json.dumps({**message, **changes}).encode()


CREATE = wire(VALID["create"])
CANCEL = wire(VALID["cancel"])
QUERY = wire(VALID["query"])


def migration_files(root: Path) -> Callable[[str], Path]:
    """Redirect only the expected resource package to a broken migration fixture."""

    def files(package: str) -> Path:
        assert package == "hestia_core"
        return root

    return files


@dataclass
class FakeClock:
    wall: datetime = START
    elapsed: float = 0

    def now(self) -> datetime:
        return self.wall

    def monotonic(self) -> float:
        return self.elapsed

    def advance_wall(self, seconds: float) -> None:
        self.wall += timedelta(seconds=seconds)

    def advance_wait(self, seconds: float) -> None:
        self.elapsed += seconds


@dataclass
class FakeReceiver:
    received: list[Delivery] = field(default_factory=list)
    confirmed: dict[Delivery, datetime] = field(default_factory=dict)

    def accept(self, delivery: Delivery) -> None:
        self.received.append(delivery)

    def confirm(self, delivery: Delivery, occurred_at: datetime) -> None:
        assert delivery in self.received
        self.confirmed[delivery] = occurred_at

    def confirmed_at(self, delivery: Delivery) -> datetime | None:
        return self.confirmed.get(delivery)
