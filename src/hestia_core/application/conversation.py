"""Bounded main dialogue. Reservations survive an interrupted host, grants do not."""

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from typing import Protocol
from uuid import uuid4
from zoneinfo import ZoneInfo

from hestia_core.application.core import RequestConflict
from hestia_core.application.dialogue import route
from hestia_core.application.memory import MemoryControls, capture_experience, memory_receipt
from hestia_core.application.ports import Ledger
from hestia_core.application.reminders import Book
from hestia_core.domain.control import Command, Key, Message, Session
from hestia_core.domain.conversation import (
    DRAFT,
    MAX_TRIES,
    Attempt,
    Part,
    Prompt,
    Response,
    Turn,
    Usage,
    admissible,
)
from hestia_core.domain.language import review_draft
from hestia_core.domain.memory_recall import MemoryAnswer, is_memory_question, recall
from hestia_core.domain.speech import claims_effect, restriction, validate_speech

type Gate = Callable[[Callable[[], None]], Awaitable[bool]]


class Model(Protocol):
    async def complete(self, prompt: Prompt, issue: Gate) -> Response: ...


@dataclass(frozen=True)
class Grant:
    id: str
    client: Model


@dataclass(frozen=True)
class Job:
    attempt: Attempt
    prompt: Prompt
    client: Model


class Conversation:
    def __init__(self, book: Book, *, timeout: float = 30) -> None:
        self.book = book
        self.owner = book.principal
        self.memory = MemoryControls(self.owner)
        self.timeout = timeout
        self.grants: dict[str, Grant] = {}
        self.epoch = uuid4().hex
        self.jobs: set[asyncio.Task[None]] = set()
        self.lock = asyncio.Lock()
        self.closed = False
        self.worker_error = False

    def now(self) -> int:
        return int(self.book.clock.now().timestamp())

    def _prune(self, ledger: Ledger) -> None:
        ledger.prune(self.owner, self.now() - 86400)

    async def recover(self) -> None:
        def reset(ledger: Ledger) -> None:
            if self.book.store.quarantined:
                return
            self._prune(ledger)
            for turn in ledger.recent(self.owner):
                if turn.status in ("pending", "failed"):
                    ledger.save_turn(
                        self.owner, replace(turn, status="interrupted", reason="restart")
                    )

        await self.book.store.transaction(reset)

    async def configure(
        self, session: Session, epoch: str, role: str, client: Model | None
    ) -> None:
        async with self.lock:
            if client and any(g.client == client for r, g in self.grants.items() if r != role):
                raise ValueError("duplicate_binding")
            if self.closed or self.epoch != epoch or role not in ("main", "backup"):
                raise ValueError("stale_revision")

            def change(ledger: Ledger) -> None:
                self.book.verify(ledger, session, control=True)
                if self.book.store.quarantined and client:
                    raise ValueError("restore_isolated")
                for turn in ledger.recent(self.owner):
                    if turn.status in ("pending", "failed"):
                        ledger.save_turn(
                            self.owner, replace(turn, status="revoked", reason="grant_changed")
                        )

            await self.book.store.transaction(change)
            if client:
                self.grants[role] = Grant(uuid4().hex, client)
            else:
                self.grants.clear()
            self.epoch = uuid4().hex

    def _context(self, ledger: Ledger, turn: Turn, binding: str) -> Prompt:
        if restriction(turn.text):
            raise ValueError("restricted_context")
        if turn.parts[0].kind == "suggest":
            return Prompt(turn.question, instructions=DRAFT)
        history: list[tuple[str, str]] = []
        source = turn.parent
        while source:
            prior = ledger.turn(Key(self.owner, source))
            if (
                not prior
                or prior.received <= self.now() - 86400
                or prior.status != "answered"
                or restriction(prior.text)
                or prior.parts[0].kind == "suggest"
                or prior.binding != binding
                or len(history) >= 4
            ):
                raise ValueError("context_unavailable")
            history.append((prior.question, prior.answer))
            source = prior.parent
        return Prompt(turn.question, tuple(reversed(history)))

    def _reserve(
        self, ledger: Ledger, turn: Turn, role: str, grant: Grant
    ) -> tuple[Turn, Job | None]:
        if turn.tries >= MAX_TRIES:
            raise ValueError("attempt_limit")
        try:
            prompt = self._context(ledger, turn, grant.id)
            reserve = prompt.reserve()
        except ValueError:
            return replace(turn, status="blocked", reason="context"), None
        if len(self.jobs) >= 4:
            return replace(turn, status="failed", binding=grant.id, reason="busy"), None
        attempt = Attempt(
            uuid4().hex, turn.request_id, grant.id, role, self.now(), reserve, turn.tries + 1
        )
        ledger.save_attempt(self.owner, attempt)
        return replace(
            turn,
            status="pending",
            reason="",
            claim=attempt.attempt_id,
            tries=attempt.number,
            binding=grant.id,
        ), Job(attempt, prompt, grant.client)

    async def memory_view(self, session: Session, data: Message) -> Message:
        def read(ledger: Ledger) -> Message:
            self.book.verify(ledger, session, control=True)
            if self.closed or self.book.store.quarantined:
                raise ValueError("restore_isolated")
            return self.memory.read(ledger, data, self.book.clock.monotonic())

        async with self.lock:
            return await self.book.store.transaction(read)

    async def submit(self, session: Session, data: Message) -> Message:
        request, kind = str(data["request_id"]), str(data["kind"])
        key = Key(self.owner, request)
        digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()
        cmd = Command(
            kind,
            request,
            request,
            datetime.fromtimestamp(int(str(data["occurred_at"])), UTC),
            digest,
        )

        def recall_answer(ledger: Ledger) -> MemoryAnswer | None:
            if (
                kind != "say"
                or data.get("target")
                or data.get("parent")
                or data.get("replace")
                or restriction(str(data.get("text", "")))
            ):
                return None
            text = str(data["text"])
            if not is_memory_question(text):
                return None
            offset = 0
            memories = []
            while True:
                page = ledger.memories(self.owner, offset, 100)
                memories.extend(page)
                if len(page) < 100:
                    break
                offset += len(page)
            return recall(
                text, memories, asked=cmd.occurred_at.astimezone(ZoneInfo(str(data["zone"])))
            )

        def accept(ledger: Ledger) -> tuple[Message, Job | None, MemoryAnswer | None]:
            self.book.verify(ledger, session, control=True)
            if self.closed or self.book.store.quarantined:
                raise ValueError("restore_isolated")
            if kind == "say":
                validate_speech(str(data["text"]))
            if existing := ledger.entry(key):
                if digest != existing.digest:
                    raise RequestConflict(key)
                return existing.receipts[0], None, recall_answer(ledger)
            self._prune(ledger)
            ledger.remember(session, cmd, self.book.clock.now())
            if answer := recall_answer(ledger):
                recall_receipt: Message = {"request_id": request, "kind": "turn_receipt"}
                # Keep only a content-free receipt. The answer is returned over this
                # one local IPC exchange and is never durable or model-visible.
                ledger.save_receipts(key, (recall_receipt,))
                return recall_receipt, None, answer
            if kind == "memory_capture":
                enabled = data["enabled"] is True
                ledger.set_memory_capture_enabled(self.owner, enabled, self.now())
                effect: Message = {
                    "request_id": request,
                    "kind": "memory_capture_receipt",
                    "enabled": enabled,
                }
                ledger.save_receipts(key, (effect,))
                return effect, None, None
            if kind in ("memory_correct", "memory_disable", "memory_delete"):
                effect = self.memory.change(
                    ledger, cmd, data, self.now(), self.book.clock.monotonic()
                )
                ledger.save_receipts(key, (effect,))
                return effect, None, None
            role = "backup" if kind == "switch_once" else "main"
            grant = self.grants.get(role)
            valid = grant is not None and data.get("grant") == grant.id
            job = None
            if kind == "say":
                if old_id := data.get("replace"):
                    old = ledger.turn(Key(self.owner, str(old_id)))
                    if (
                        not old
                        or old.status not in ("pending", "failed")
                        or data.get("claim") != old.claim
                    ):
                        raise ValueError("stale_revision")
                    ledger.save_turn(
                        self.owner, replace(old, status="withdrawn", reason="replaced")
                    )
                turn = route(self.book, ledger, session, cmd, data)
                if not data.get("target") and not data.get("parent") and not data.get("replace"):
                    item = capture_experience(
                        ledger,
                        self.owner,
                        str(data["text"]),
                        request,
                        int(str(data["occurred_at"])),
                        str(data["zone"]),
                        self.now(),
                    )
                    if item:
                        turn = replace(
                            turn,
                            parts=turn.parts
                            + (
                                Part(
                                    uuid4().hex,
                                    "memory_saved",
                                    "已自动保存一条本机经历摘要，可在「记忆」中查看、纠正或删除。",
                                    item.memory_id,
                                    item.revision,
                                ),
                            ),
                        )
                if turn.question:
                    if grant and valid:
                        turn, job = self._reserve(ledger, turn, role, grant)
                    else:
                        turn = replace(turn, status="blocked", reason="disabled")
            else:
                prior = ledger.turn(Key(self.owner, str(data["target"])))
                if (
                    not prior
                    or prior.claim != data["claim"]
                    or prior.status not in ("pending", "failed")
                ):
                    raise ValueError("stale_revision")
                if kind == "dismiss":
                    turn = replace(prior, status="withdrawn", reason="dismissed")
                elif (
                    kind in ("retry", "switch_once")
                    and grant
                    and valid
                    and prior.status == "failed"
                ):
                    if role == "backup" and (prior.parent or prior.binding == grant.id):
                        raise ValueError("not_available")
                    turn, job = self._reserve(ledger, prior, role, grant)
                else:
                    raise ValueError("not_available")
            ledger.save_turn(self.owner, turn)
            self._prune(ledger)
            receipt: Message = {"request_id": request, "kind": "turn_receipt"}
            part = turn.parts[0]
            if part.kind == "remember" and part.target and part.revision:
                receipt = memory_receipt(request, part.kind, part.target, part.revision)
            ledger.save_receipts(key, (receipt,))
            return receipt, job, None

        async with self.lock:
            receipt, job, answer = await self.book.store.transaction(accept)
            self.book.changed.set()
            if job:
                task = asyncio.create_task(self._run(job))
                self.jobs.add(task)
                task.add_done_callback(self._done)
            if answer:
                return {**receipt, "memory_answer": asdict(answer)}
            return receipt

    def _done(self, task: asyncio.Task[None]) -> None:
        self.jobs.discard(task)
        if not task.cancelled() and task.exception():
            self.worker_error = True

    def _allowed(
        self, ledger: Ledger, turn: Turn | None, attempt: Attempt, prepared: Prompt
    ) -> bool:
        # The wire body was already assembled before TLS. Rebuilding a *different*
        # legal prompt must not authorize dispatch or publication of the old one.
        if turn and turn.status == "pending" and turn.claim == attempt.attempt_id:
            try:
                if (
                    turn.binding != attempt.binding
                    or self._context(ledger, turn, attempt.binding) != prepared
                ):
                    raise ValueError("changed_context")
            except ValueError:
                ledger.save_turn(self.owner, replace(turn, status="blocked", reason="context"))
                return False
        grant = self.grants.get(attempt.route)
        return admissible(
            current=turn is not None
            and turn.status == "pending"
            and turn.received > self.now() - 86400,
            claim=turn is not None and turn.claim == attempt.attempt_id,
            scope=grant is not None
            and grant.id == attempt.binding
            and not self.closed
            and not self.book.closing
            and not self.book.store.quarantined,
        )

    async def _issue(self, job: Job, write: Callable[[], None]) -> bool:
        # TLS may be slow. Only after it is ready, serialize the final gate and
        # hand a bounded request to the transport with no yield in between.
        def mark(ledger: Ledger) -> bool:
            attempt = job.attempt
            item = ledger.attempt(Key(self.owner, attempt.attempt_id))
            turn = ledger.turn(Key(self.owner, attempt.request_id))
            if not item or item.sent or not self._allowed(ledger, turn, item, job.prompt):
                return False
            ledger.save_attempt(self.owner, replace(item, sent=True))
            return True

        async with self.lock:
            if not await self.book.store.transaction(mark):
                return False
            write()
            return True

    async def _finish(self, job: Job, result: Response, *, timeout: bool = False) -> None:
        def finish(ledger: Ledger) -> None:
            item = ledger.attempt(Key(self.owner, job.attempt.attempt_id))
            if not item:
                raise RuntimeError("missing_attempt")
            turn = ledger.turn(Key(self.owner, item.request_id))
            valid = self._allowed(ledger, turn, item, job.prompt)
            reason = result.error or ("" if result.answer and item.sent else "invalid_response")
            if not reason and claims_effect(result.answer):
                reason = "unconfirmed"
            if not timeout:
                if not item.sent:
                    item = item.settle(1, Usage(0, 0))
                elif result.usage is not None and not item.version:
                    item = item.settle(1, result.usage)
            ledger.save_attempt(
                self.owner, replace(item, outcome=(reason or "answered") if valid else "late")
            )
            if valid and turn:
                if (
                    not reason
                    and turn.parts[0].kind == "suggest"
                    and not review_draft(turn.question, result.answer, turn.anchor, turn.zone)
                ):
                    ledger.save_turn(self.owner, replace(turn, status="blocked", reason="clarify"))
                    ledger.save_attempt(self.owner, replace(item, outcome="clarify"))
                    return
                ledger.save_turn(
                    self.owner,
                    replace(
                        turn,
                        status="failed" if reason else "answered",
                        reason=reason,
                        answer="" if reason else result.answer,
                    ),
                )

        async with self.lock:
            await self.book.store.transaction(finish)

    async def _run(self, job: Job) -> None:
        async def issue(write: Callable[[], None]) -> bool:
            return await self._issue(job, write)

        async def call() -> Response:
            try:
                async with asyncio.timeout(self.timeout + 15):
                    return await job.client.complete(job.prompt, issue)
            except TimeoutError:
                return Response(error="timeout")
            except OSError, ValueError:
                return Response(error="network")

        worker = asyncio.create_task(call())
        try:
            done, _ = await asyncio.wait([worker], timeout=self.timeout)
            if not done:
                await self._finish(job, Response(error="timeout"), timeout=True)
            await self._finish(job, await worker)
        finally:
            if not worker.done():
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

    async def correct(
        self, attempt_id: str, version: int, usage: Usage, micros: int, currency: str
    ) -> None:
        # Trusted reconciliation only. Never exposed as a client command.
        def settle(ledger: Ledger) -> None:
            item = ledger.attempt(Key(self.owner, attempt_id))
            if not item or not item.sent:
                raise ValueError("not_found")
            updated = item.settle(version, usage, micros, currency)
            if updated != item:
                ledger.save_attempt(self.owner, updated)

        await self.book.store.transaction(settle)

    async def snapshot(self, session: Session, offset: int = 0) -> Message:
        def read(ledger: Ledger) -> Message:
            self.book.verify(ledger, session, control=False)
            if self.book.store.quarantined:
                return {
                    "turns": [],
                    "usage": [],
                    "epoch": self.epoch,
                    "grants": {},
                    "worker_error": self.worker_error,
                }
            self._prune(ledger)
            visible = []
            remaining = 950000
            for t in ledger.recent(self.owner):
                if t.received <= self.now() - 86400:
                    continue
                if t.status == "answered" and claims_effect(t.answer):
                    t = replace(t, status="blocked", answer="", reason="unconfirmed")
                record = asdict(t)
                del record["question"]
                # Leave room in the one-MiB frame for metering and the envelope.
                remaining -= len(json.dumps(record, ensure_ascii=False).encode()) + 1
                if remaining < 0:
                    break
                visible.append(record)
            return {
                "turns": visible,
                "usage": [
                    dict(asdict(a), held=a.held, reference_nanos=a.reference_nanos)
                    for a in ledger.usage(self.owner, offset)
                ],
                "epoch": self.epoch,
                "grants": {role: g.id for role, g in self.grants.items()},
                "worker_error": self.worker_error,
            }

        async with self.lock:
            return await self.book.store.transaction(read)

    async def close(self) -> None:
        async with self.lock:
            self.closed = True
            self.grants.clear()
            for job in self.jobs:
                job.cancel()
        await asyncio.gather(*self.jobs, return_exceptions=True)
