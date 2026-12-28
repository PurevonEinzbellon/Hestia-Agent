"""Explicit local management inside the dialogue writer's transaction."""

from dataclasses import dataclass, replace
from uuid import uuid4

from hestia_core.application.ports import Ledger
from hestia_core.domain.control import Command, Key, Message
from hestia_core.domain.conversation import Part, Turn
from hestia_core.domain.memory import PAGE_SIZE, SCOPE, Declaration, Memory, experience_summary


def remember(
    ledger: Ledger, owner: str, note: Declaration, source: str, anchor: int, zone: str, now: int
) -> Turn:
    item = Memory(
        memory_id=uuid4().hex,
        revision=1,
        fact=note.fact,
        source_id=source,
        source_at=anchor,
        zone=zone,
        recorded_at=now,
        fact_source=source,
        fact_at=anchor,
        fact_zone=zone,
        changed_at=now,
        proactive_blocked=note.proactive_blocked,
        cloud_blocked=note.cloud_blocked,
    )
    existing = ledger.matching_memory(owner, note.fact)
    if existing is not None:
        # A direct confirmation may promote a summary, never loosen a ban or
        # give a repeated fact another ID that bypasses a previous restriction.
        promoted = existing.reason == "experience"
        item = replace(
            existing,
            reason="explicit",
            fact=note.fact if promoted else existing.fact,
            fact_source=source if promoted else existing.fact_source,
            fact_at=anchor if promoted else existing.fact_at,
            fact_zone=zone if promoted else existing.fact_zone,
            proactive_blocked=existing.proactive_blocked or note.proactive_blocked,
            cloud_blocked=existing.cloud_blocked or note.cloud_blocked,
        )
        if item != existing:
            item = replace(item, revision=existing.revision + 1, changed_at=now)
    if item != existing:
        ledger.put_memory(owner, item)
    # Do not create a second copy that could outlive a correction or deletion.
    label = f"提交时已固定为本机记忆 v{item.revision}，未发给模型。"
    if item.proactive_blocked:
        label += "已禁止主动提起。"
    if item.cloud_blocked:
        label += "已停用云端用途。"
    part = Part(
        uuid4().hex, "remember", label + "当前状态见「记忆」。", item.memory_id, item.revision
    )
    return Turn(source, "记住 · 此处不保留正文", anchor, zone, now, (part,))


def capture_experience(
    ledger: Ledger, owner: str, text: str, source: str, anchor: int, zone: str, now: int
) -> Memory | None:
    """Capture only a deterministic, single-source local milestone summary."""
    fact = experience_summary(text)
    if (
        fact is None
        or not ledger.memory_capture_enabled(owner)
        or ledger.matching_memory(owner, fact, unique=False) is not None
    ):
        return None
    item = Memory(
        memory_id=uuid4().hex,
        revision=1,
        fact=fact,
        source_id=source,
        source_at=anchor,
        zone=zone,
        recorded_at=now,
        fact_source=source,
        fact_at=anchor,
        fact_zone=zone,
        changed_at=now,
        proactive_blocked=False,
        cloud_blocked=True,
        reason="experience",
    )
    ledger.put_derived_memory(owner, item, source, 1)
    return item


def memory_receipt(request: str, action: str, target: str, revision: int) -> Message:
    return dict(
        request_id=request, kind="memory_receipt", action=action, target=target, revision=revision
    )


def _current(ledger: Ledger, owner: str, data: Message) -> Memory:
    item = ledger.memory(Key(owner, str(data["target"])))
    if not item or item.revision != data["revision"]:
        raise ValueError("stale_revision")
    return item


@dataclass(frozen=True)
class Review:
    target: str
    revision: int
    claim: str
    expires: float
    family: tuple[tuple[str, int], ...]


class MemoryControls:
    """One short-lived, content-free review per local owner and Core lifetime."""

    def __init__(self, owner: str) -> None:
        self.owner = owner
        self.review: Review | None = None

    def read(self, ledger: Ledger, data: Message, elapsed: float) -> Message:
        if data["kind"] == "memory_list":
            items = ledger.memories(self.owner, int(str(data["offset"])), PAGE_SIZE + 1)
            return {
                "memories": [item.management_view() for item in items[:PAGE_SIZE]],
                "more": len(items) > PAGE_SIZE,
                "automatic_capture": ledger.memory_capture_enabled(self.owner),
            }
        if data["kind"] != "memory_review" or data.get("scope") != SCOPE:
            raise ValueError("invalid_command")
        item = _current(ledger, self.owner, data)
        family = ledger.memory_family(self.owner, item.fact_source)
        self.review = Review(item.memory_id, item.revision, uuid4().hex, elapsed + 120, family)
        return {
            "claim": self.review.claim,
            "scope": SCOPE,
            "memory": item.management_view(),
            "affected_count": len(family),
        }

    def change(
        self, ledger: Ledger, cmd: Command, data: Message, now: int, elapsed: float
    ) -> Message:
        item = _current(ledger, self.owner, data)
        if cmd.kind == "memory_correct":
            updated = item.correct(
                str(data["text"]),
                cmd.request_id,
                int(cmd.occurred_at.timestamp()),
                str(data["zone"]),
                now,
            )
            duplicate = ledger.matching_memory(self.owner, updated.fact)
            if duplicate and duplicate.memory_id != item.memory_id:
                raise ValueError("duplicate_memory")
            ledger.put_memory(self.owner, updated)
        elif cmd.kind == "memory_disable":
            ledger.put_memory(self.owner, item.disable(str(data["purpose"]), now))
        elif cmd.kind == "memory_delete":
            review = self.review
            if (
                not review
                or data.get("scope") != SCOPE
                or review.target != item.memory_id
                or review.revision != item.revision
                or review.claim != data.get("claim")
                or elapsed >= review.expires
                or review.family != ledger.memory_family(self.owner, item.fact_source)
            ):
                raise ValueError("review_required")
            ledger.erase_memory(self.owner, item, now)
        else:
            raise ValueError("invalid_command")
        if self.review and self.review.target == item.memory_id:
            self.review = None
        receipt = memory_receipt(
            cmd.request_id, cmd.kind.removeprefix("memory_"), item.memory_id, item.revision + 1
        )
        if cmd.kind == "memory_delete":
            receipt.update(scope=SCOPE, cleanup="local_logical")
        if cmd.kind == "memory_disable":
            receipt["purpose"] = data["purpose"]
        return receipt
