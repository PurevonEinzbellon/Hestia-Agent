"""A local promise. Times are absolute UTC seconds; the input anchor never moves."""

from dataclasses import dataclass, field, replace
from datetime import datetime

from hestia_core.domain.control import Command
from hestia_core.domain.handoff import Handoff

STAGES = ("first", "margin", "last")


@dataclass(frozen=True)
class Schedule:
    zone: str
    anchor: int
    due: int
    deadline: int | None = None
    margin: int = 0
    minimum: int = 0
    notice: int = 0

    def __post_init__(self) -> None:
        # A plain alarm is not an open-ended licence to catch up tomorrow.
        if self.deadline is None:
            if self.margin or self.minimum or self.notice:
                raise ValueError("missing_deadline")
        elif self.due >= self.end or (self.margin and self.margin <= self.minimum + self.notice):
            raise ValueError("invalid_window")

    @property
    def end(self) -> int:
        if self.deadline is None:
            return self.due + 60
        return self.deadline - self.minimum

    def stages(self) -> list[tuple[int, int]]:
        stages = [(self.due, 0)]
        if self.deadline is not None:
            if self.margin:
                stages.append((max(self.due, self.deadline - self.margin), 1))
            if self.notice:
                stages.append((max(self.due, self.end - self.notice), 2))
        return stages


@dataclass(frozen=True)
class Action:
    command: Command
    title: str = ""
    schedule: Schedule | None = None
    once: bool = False
    revision: int = 0
    until: int | None = None


@dataclass(frozen=True)
class Notice:
    target: str
    stage: str
    operation: str
    attempt: str
    revision: int
    submitted: int
    result: str = "unknown"
    observed: int | None = None


@dataclass(frozen=True)
class Reminder:
    target: str
    title: str
    schedule: Schedule | None
    once: bool
    revision: int = 1
    control_version: int = 1
    status: str = "active"
    read: bool = False
    acknowledged: bool = False
    stopped: bool = False
    rank: int = -1
    snooze: int | None = None
    snooze_id: str | None = None
    expired: bool = False
    paused: bool = False
    handoff: Handoff = field(default_factory=Handoff)
    # First revision of the current delivery cycle. Ordinary edits never mint a cycle.
    cycle_revision: int = 1

    @property
    def handoff_pending(self) -> bool:
        return self.handoff.pending or (
            self.handoff.owner == "phone"
            and (
                self.handoff.task_revision != self.revision
                or self.handoff.control_version != self.control_version
            )
        )

    def candidates(self) -> list[tuple[int, int]]:
        window = self.schedule
        if not window or self.status != "active" or self.stopped or self.expired or self.paused:
            return []
        if self.once and self.rank >= 0:
            return []
        stages = [(t, i) for t, i in window.stages() if i > self.rank]
        if self.snooze is not None:
            # The next explicit request covers any intervening stages.
            stages = [(max(t, self.snooze), i) for t, i in stages]
            stages.append((max(window.due, self.snooze), self.rank))
        return stages

    @property
    def end(self) -> int:
        if not self.schedule:
            raise ValueError("no_active_alarm")
        if self.snooze and self.schedule.deadline is None:
            return max(self.schedule.due, self.snooze) + 60
        return self.schedule.end

    @property
    def wake(self) -> int | None:
        stages = self.candidates()
        if not stages or not self.schedule:
            return None
        return min(min(stages)[0], self.end)

    def plan(self, *, held: bool) -> str:
        if self.handoff.owner != "mac":
            return "handoff_pending" if self.handoff_pending else "phone_verified"
        if self.paused:
            return "paused"
        if self.snooze is not None and self.snooze >= self.end:
            return "expires_before_snooze"
        if self.wake is None:
            return "none"
        return "held" if held else "scheduled"

    def advance(self, now: int) -> tuple[Reminder, str | None]:
        if not self.schedule or self.wake is None or now < self.wake:
            return self, None
        if now >= self.end:
            return replace(self, expired=True), None
        rank = max(i for t, i in self.candidates() if t <= now)
        stage = STAGES[rank]
        if self.snooze_id:
            stage = f"later:{self.snooze_id}"
        elif self.cycle_revision > 1:
            stage = f"{stage}@{self.cycle_revision}"
        schedule = self.schedule
        if self.snooze and schedule.deadline is None:
            schedule = replace(schedule, due=max(schedule.due, self.snooze))
        return replace(self, schedule=schedule, rank=rank, snooze=None, snooze_id=None), stage

    def edit(self, action: Action, now: datetime) -> Reminder:
        kind = action.command.kind
        if kind != "cancel_request" and action.revision != self.revision:
            raise ValueError("stale_revision")
        if self.status != "active":
            raise ValueError("closed_task")
        next_revision = self.revision + 1
        next_control_version = self.control_version + 1
        updated = replace(
            self,
            revision=next_revision,
            control_version=next_control_version,
            handoff=self.handoff.with_mac_versions(next_revision, next_control_version),
        )
        match kind:
            case "cancel_request":
                return replace(updated, status="cancelled")
            case "complete":
                return replace(updated, status="reported_done")
            case "read":
                return replace(updated, read=True)
            case "ack":
                return replace(updated, acknowledged=True)
            case "stop":
                return replace(updated, stopped=True, paused=False)
        if self.stopped or not self.schedule:
            raise ValueError("no_active_alarm")
        match kind:
            case "reschedule" if action.schedule:
                if action.schedule.end <= now.timestamp():
                    raise ValueError("expired_window")
                if self.once and self.rank >= 0:
                    raise ValueError("once_used")
                moved = (
                    action.schedule.due != self.schedule.due
                    and action.schedule.due > now.timestamp()
                )
                updated = replace(updated, schedule=action.schedule, expired=False)
                if moved:
                    # A new first alarm supersedes an old deferral. Preserve every
                    # previous notice; only a consumed cycle needs new stage keys.
                    updated = replace(updated, snooze=None, snooze_id=None)
                    if self.rank >= 0:
                        updated = replace(updated, rank=-1, cycle_revision=next_revision)
                if not replace(updated, paused=False).candidates():
                    raise ValueError("no_remaining_stage")
                return updated
            case "snooze" if action.until is not None:
                if (
                    action.until <= max(now.timestamp(), self.schedule.due)
                    or (self.schedule.deadline is not None and action.until >= self.end)
                    or self.expired
                ):
                    raise ValueError("outside_window")
                if self.once and self.rank >= 0:
                    raise ValueError("once_used")
                return replace(updated, snooze=action.until, snooze_id=action.command.request_id)
            case "pause" if not self.paused and self.wake is not None:
                return replace(updated, paused=True)
            case "resume" if self.paused:
                if self.end <= now.timestamp():
                    raise ValueError("expired_window")
                return replace(updated, paused=False)
            case "resume" if self.snooze is not None:
                return replace(updated, snooze=None, snooze_id=None)
            case _:
                raise ValueError("invalid_transition")
