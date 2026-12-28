"""Versioned ownership transfer for one locally persisted reminder."""

from dataclasses import dataclass, replace
from typing import Literal

type Phase = Literal["mac_owned", "yielded", "phone_active", "phone_verified"]

# Local engineering budgets in seconds, not a platform delivery guarantee.
REGISTRATION_GRACE = 30
EXECUTION_RESERVE = 30
MIN_ACTIVATION_TIME = 15
WARN_BEFORE = 10


@dataclass(frozen=True)
class Handoff:
    """A02's durable transfer state, embedded in the reminder it governs.

    The transport must authenticate ``device_id`` and registration evidence before
    invoking ``activate`` or ``verify``. Those strings are identifiers, not credentials.
    """

    phase: Phase = "mac_owned"
    generation: int = 0
    device_id: str | None = None
    task_revision: int = 1
    control_version: int = 1
    valid_until: int | None = None
    registration_id: str | None = None
    activate_by: int | None = None

    def __post_init__(self) -> None:
        if type(self.phase) is not str or self.phase not in (
            "mac_owned",
            "yielded",
            "phone_active",
            "phone_verified",
        ):
            raise ValueError("invalid_handoff_phase")
        if (
            type(self.generation) is not int
            or type(self.task_revision) is not int
            or type(self.control_version) is not int
            or not 0 <= self.generation <= 2147483647
            or not 1 <= self.task_revision <= 2147483647
            or not 1 <= self.control_version <= 2147483647
        ):
            raise ValueError("invalid_handoff_version")
        if self.phase == "mac_owned":
            if (
                self.device_id is not None
                or self.registration_id is not None
                or self.valid_until is not None
                or self.activate_by is not None
            ):
                raise ValueError("invalid_mac_handoff")
        elif not self.device_id or not self._valid_id(self.device_id):
            raise ValueError("invalid_handoff_device")
        if self.phase != "mac_owned" and (
            not self.generation or type(self.valid_until) is not int or self.valid_until <= 0
        ):
            raise ValueError("invalid_handoff_window")
        if self.activate_by is not None and (
            type(self.activate_by) is not int
            or self.valid_until is None
            or not 0 < self.activate_by <= self.valid_until - EXECUTION_RESERVE
        ):
            raise ValueError("invalid_activation_window")
        if self.phase in ("yielded",) and self.registration_id is not None:
            raise ValueError("unexpected_registration")
        if self.phase in ("phone_active", "phone_verified") and not self._valid_id(
            self.registration_id
        ):
            raise ValueError("missing_registration")

    @staticmethod
    def _valid_id(value: str | None) -> bool:
        return bool(
            type(value) is str
            and value
            and len(value) <= 128
            and all(char.isascii() and (char.isalnum() or char in "._:-") for char in value)
        )

    @property
    def owner(self) -> Literal["mac", "phone", "none"]:
        if self.phase == "mac_owned":
            return "mac"
        if self.phase == "yielded":
            return "none"
        return "phone"

    @property
    def pending(self) -> bool:
        return self.phase in ("yielded", "phone_active")

    def warning(self, task_revision: int, control_version: int, now: int) -> str | None:
        if self.phase == "mac_owned":
            return None
        if self.task_revision != task_revision or self.control_version != control_version:
            return "version_changed"
        if self.phase == "phone_verified":
            return None
        if self.valid_until is None or now >= self.valid_until:
            return "handoff_expired"
        if self.phase == "phone_active":
            return "registration_unconfirmed"
        if self.activate_by is None or now >= self.activate_by:
            return "activation_unconfirmed"
        if now >= self.activate_by - WARN_BEFORE:
            return "activation_due"
        return None

    def with_mac_versions(self, task_revision: int, control_version: int) -> Handoff:
        """Keep the local owner aligned when a Mac-owned task is edited."""
        if self.phase != "mac_owned":
            return self
        if (
            type(task_revision) is not int
            or type(control_version) is not int
            or task_revision < self.task_revision
            or control_version < self.control_version
        ):
            raise ValueError("stale_handoff_version")
        return replace(self, task_revision=task_revision, control_version=control_version)

    def yield_to(
        self,
        device_id: str,
        *,
        task_revision: int,
        control_version: int,
        valid_until: int,
        now: int,
        has_unknown_effect: bool,
        next_wake: int | None = None,
    ) -> Handoff:
        """Durably remove Mac's execution authority before activation is sent."""
        if (
            type(task_revision) is not int
            or type(control_version) is not int
            or type(now) is not int
        ):
            raise ValueError("stale_handoff_version")
        if not self._valid_id(device_id):
            raise ValueError("invalid_handoff_device")
        if self.phase != "mac_owned":
            raise ValueError("handoff_already_started")
        if self.generation == 2147483647:
            raise ValueError("handoff_generation_exhausted")
        if task_revision != self.task_revision or control_version != self.control_version:
            raise ValueError("stale_handoff_version")
        if type(valid_until) is not int or valid_until <= now:
            raise ValueError("invalid_handoff_window")
        if has_unknown_effect:
            raise ValueError("effect_unknown")
        wake = now if next_wake is None else next_wake
        if type(wake) is not int or wake >= valid_until:
            raise ValueError("invalid_handoff_window")
        activate_by = min(wake + REGISTRATION_GRACE, valid_until - EXECUTION_RESERVE)
        if activate_by - now < MIN_ACTIVATION_TIME:
            raise ValueError("handoff_too_late")
        return replace(
            self,
            phase="yielded",
            generation=self.generation + 1,
            device_id=device_id,
            valid_until=valid_until,
            activate_by=activate_by,
            registration_id=None,
        )

    def activate(
        self,
        *,
        device_id: str,
        generation: int,
        task_revision: int,
        control_version: int,
        current_task_revision: int,
        current_control_version: int,
        now: int,
        registration_id: str,
    ) -> Handoff:
        """Record a phone's durable local registration (phase 2)."""
        if (
            type(generation) is not int
            or type(task_revision) is not int
            or type(control_version) is not int
            or type(current_task_revision) is not int
            or type(current_control_version) is not int
            or type(now) is not int
            or task_revision != current_task_revision
            or control_version != current_control_version
        ):
            raise ValueError("stale_handoff")
        if (
            self.phase in ("phone_active", "phone_verified")
            and self.device_id == device_id
            and self.generation == generation
            and self.task_revision == task_revision
            and self.control_version == control_version
            and self.registration_id == registration_id
        ):
            return self
        if self.valid_until is None or now >= self.valid_until:
            raise ValueError("stale_handoff")
        if (
            self.phase != "yielded"
            or self.device_id != device_id
            or self.generation != generation
            or self.task_revision != task_revision
            or self.control_version != control_version
        ):
            raise ValueError("stale_handoff")
        if not self._valid_id(registration_id):
            raise ValueError("invalid_registration")
        if self.activate_by is None or now >= self.activate_by:
            raise ValueError("activation_too_late")
        return replace(self, phase="phone_active", registration_id=registration_id)

    def verify(
        self,
        *,
        generation: int,
        registration_id: str,
        current_task_revision: int,
        current_control_version: int,
        now: int,
    ) -> Handoff:
        """Record Core's authenticated confirmation of the exact registration."""
        if (
            type(generation) is not int
            or type(current_task_revision) is not int
            or type(current_control_version) is not int
            or type(now) is not int
            or self.task_revision != current_task_revision
            or self.control_version != current_control_version
        ):
            raise ValueError("stale_handoff")
        if (
            self.phase == "phone_verified"
            and self.generation == generation
            and self.registration_id == registration_id
        ):
            return self
        if self.valid_until is None or now >= self.valid_until:
            raise ValueError("stale_handoff")
        if (
            self.phase != "phone_active"
            or self.generation != generation
            or self.registration_id != registration_id
        ):
            raise ValueError("stale_handoff")
        return replace(self, phase="phone_verified")
