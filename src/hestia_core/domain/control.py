"""Request identity, controlled sessions and the state of one independent intent."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

type Message = dict[str, object]
type State = Literal["blocked", "pending", "cancelled", "submitted"]


@dataclass(frozen=True)
class Session:
    """A trusted synthetic binding, never obtained from the command body."""

    principal: str
    session_id: str
    expires_at: datetime
    can_control: bool = True

    def __post_init__(self) -> None:
        if not self.principal or not self.session_id or self.expires_at.utcoffset() is None:
            raise ValueError("invalid_session")

    def require_active(self, now: datetime, *, control: bool = False) -> None:
        if now >= self.expires_at or (control and not self.can_control):
            raise PermissionError("not_authorized")


@dataclass(frozen=True)
class Key:
    principal: str
    request_id: str


@dataclass(frozen=True)
class Command:
    kind: str
    request_id: str
    target: str
    occurred_at: datetime
    digest: str
    intents: tuple[str, ...] = ()
    selected: str | None = None


@dataclass(frozen=True)
class Block:
    epoch: int
    selected: str | None

    def covers(self, intent_id: str) -> bool:
        return self.selected is None or self.selected == intent_id


@dataclass(frozen=True)
class Delivery:
    key: Key
    intent_id: str
    instance_id: str
    operation_id: str
    attempt_id: str


@dataclass(frozen=True)
class Intent:
    intent_id: str
    state: State
    control_epoch: int
    task_id: str | None
    instance_id: str | None
    operation_id: str | None
    delivery: Delivery | None = None
    effect: Message | None = None


@dataclass(frozen=True)
class Reply:
    # Immutable receipt identities from the first submission, plus a fresh snapshot.
    receipts: tuple[Message, ...]
    intents: tuple[Intent, ...]
    blocks: tuple[Block, ...]


def timestamp(value: datetime) -> str:
    if value.utcoffset() is None:
        raise ValueError("missing_offset")
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")
