"""One revocable, read-only M5B installation. All mutations run on the Core loop."""

import secrets
from collections.abc import Callable
from dataclasses import dataclass


@dataclass
class Candidate:
    peer: str
    attempt: str
    expires: float
    mac: bool = False
    phone: bool = False


class Pairing:
    def __init__(
        self,
        peer: str | None,
        persist: Callable[[str | None], None],
        monotonic: Callable[[], float],
    ) -> None:
        self.peer = peer
        self.persist = persist
        self.now = monotonic
        self.candidate: Candidate | None = None
        self.completed_attempt: str | None = None
        self.ticket: str | None = None
        self.deadline = 0.0

    def issue(self) -> str:
        if self.peer:
            raise ValueError("revoke_first")
        self.candidate = None
        self.ticket = secrets.token_hex(32)
        self.deadline = self.now() + 120
        return self.ticket

    def cancel_pending(self) -> None:
        """Do not carry a QR code or unfinished consent onto another LAN."""
        self.ticket = None
        self.candidate = None

    def expire(self) -> None:
        if self.now() >= self.deadline:
            self.ticket = None
        if self.candidate and self.now() >= self.candidate.expires:
            self.candidate = None

    def join(self, peer: str, ticket: str) -> str:
        self.expire()
        if not self.ticket or not secrets.compare_digest(self.ticket, ticket):
            return "denied"
        self.ticket = None
        self.candidate = Candidate(peer, secrets.token_hex(16), self.now() + 120)
        return "verify " + self.candidate.attempt

    def confirm(self, attempt: str, *, phone: str | None) -> str:
        # None is reserved for the local Mac control pipe, never a wire value.
        self.expire()
        if phone is not None and phone == self.peer and attempt == self.completed_attempt:
            return "paired"
        pending = self.candidate
        if not pending or pending.attempt != attempt:
            return "denied"
        if phone is None:
            pending.mac = True
        elif phone == pending.peer:
            pending.phone = True
        else:
            return "denied"
        # The wire side polls with the same attempt after the Mac approves.
        # A committed reply may be lost. Replay it only for this exact phone
        # and attempt, without persisting again or opening a new grant.
        if phone is None or not pending.mac or not pending.phone:
            return "waiting"
        self.persist(pending.peer)
        self.peer = pending.peer
        self.completed_attempt = pending.attempt
        self.candidate = None
        return "paired"

    def access(self, peer: str) -> str:
        self.expire()
        if self.peer == peer:
            return "paired"
        if self.candidate and self.candidate.peer == peer and self.candidate.phone:
            return "waiting"
        return "denied"

    def revoke(self, peer: str) -> str:
        self.expire()
        if self.candidate and self.candidate.peer == peer:
            self.cancel_pending()
            return "revoked"
        if self.peer != peer:
            return "denied"
        self.persist(None)
        self.peer = None
        self.completed_attempt = None
        return "revoked"
