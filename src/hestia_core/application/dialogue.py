"""Commit explicit speech acts through Book, never through a model tool call."""

import hashlib
import json
from dataclasses import asdict, replace
from datetime import UTC, datetime
from uuid import uuid4
from zoneinfo import ZoneInfo

from hestia_core.application.memory import remember
from hestia_core.application.ports import Ledger
from hestia_core.application.reminders import Book
from hestia_core.domain.control import Command, Key, Message, Session
from hestia_core.domain.conversation import Part, Turn
from hestia_core.domain.language import CONDITIONAL, LABELS, Proposal, propose, split
from hestia_core.domain.memory import declaration
from hestia_core.domain.reminder import Action, Reminder
from hestia_core.domain.speech import Restriction, restriction


def summary(t: Reminder, *, held: bool) -> str:
    if t.status == "reported_done":
        return "本人报告已完成"
    if t.status == "cancelled":
        return "已取消"
    if t.stopped:
        return "已停催，完成待核"
    if t.paused:
        return "已暂停"
    if t.schedule is None:
        return "备忘"
    plan = t.plan(held=held)
    if plan == "handoff_pending":
        return "手机接管状态待核，未确认新安排"
    if plan == "phone_verified":
        return "手机登记已核实，呈现待核"
    if plan == "held":
        return "已暂停全部派发，恢复后按剩余窗口复核"
    if plan == "expires_before_snooze":
        return "暂缓超出可行动窗口，不会补响"
    if t.wake is None:
        return "无后续提醒，完成待核"
    return "下次 " + datetime.fromtimestamp(t.wake, ZoneInfo(t.schedule.zone)).strftime(
        "%m-%d %H:%M %Z"
    )


def apply_part(
    book: Book, ledger: Ledger, session: Session, intent: str, item: Proposal, anchor: int
) -> Part:
    task, kind = item.task, item.kind
    now = book.clock.now()
    if kind not in LABELS:
        return Part(intent, kind, "" if kind == "chat" else item.text)
    if kind == "query" and task:
        status = summary(task, held=ledger.held())
        return Part(intent, kind, f"{task.title}：{status}", task.target, task.revision)
    if item.schedule and item.schedule.due <= now.timestamp():
        return Part(intent, "clarify", "原时刻已过，请给出新的时间。")
    if (not task and (not item.text or len(item.text) > 200 or not item.text.isprintable())) or (
        task and task.status != "active"
    ):
        return Part(intent, "clarify", "请核对事项名称或当前状态，未改动。")
    op = {"memo": "create_request", "alarm": "create_request", "cancel": "cancel_request"}.get(
        kind, kind
    )
    target = task.target if task else intent
    digest = hashlib.sha256(json.dumps(asdict(item), sort_keys=True).encode()).hexdigest()
    command = Command(
        op,
        intent,
        target,
        datetime.fromtimestamp(anchor, UTC),
        digest,
        ("local",) if not task else (),
    )
    action = Action(command, item.text, item.schedule, item.once, task.revision if task else 0)
    if task:
        # Validate before touching the command ledger, so a rejected sibling is independent.
        try:
            task.edit(action, now)
        except ValueError:
            return Part(intent, "clarify", "当前状态不允许此操作，请在委托详情核对。")
    receipt = book.admit(ledger, session, action)
    updated = ledger.reminder(Key(book.principal, target))
    if receipt["kind"] == "blocked" or not updated:
        return Part(intent, "blocked", "先到的取消已生效。")
    label = f"{LABELS[kind]}：{updated.title}"
    if item.schedule:
        label += " · " + summary(updated, held=ledger.held())
        if end := item.schedule.deadline:
            label += " · 截止 " + datetime.fromtimestamp(
                end, ZoneInfo(item.schedule.zone)
            ).strftime("%m-%d %H:%M")
        if updated.once:
            label += " · 仅一次"
    return Part(intent, kind, label, target, updated.revision)


def _seal_history(ledger: Ledger, principal: str, reference: str | None) -> str | None:
    # Only explicit links establish a scope. Independent questions may be in
    # flight at the same time. Never guess a topic from the latest question.
    turns = ledger.recent(principal)
    roots: dict[str, str] = {}
    for prior in reversed(turns):
        parent = prior.parent
        roots[prior.request_id] = roots.get(parent, parent) if parent else prior.request_id
    root = roots.get(reference) if reference else None
    if reference and not root:
        return None
    for prior in turns:
        if root and roots[prior.request_id] != root:
            continue
        if prior.status in ("pending", "failed"):
            ledger.save_turn(principal, replace(prior, status="revoked", reason="privacy"))
        elif prior.status == "answered" and prior.binding:
            ledger.save_turn(principal, replace(prior, binding=""))
    return "范围：所引用的对话及同源续接。" if root else "范围：此前全部短期对话。"


def route(book: Book, ledger: Ledger, session: Session, command: Command, data: Message) -> Turn:
    text, zone = str(data["text"]), ZoneInfo(str(data["zone"]))
    anchor = int(command.occurred_at.timestamp())
    target = str(data["target"]) if "target" in data else None
    revision = int(str(data["revision"])) if target else None
    limit = restriction(text)
    note = declaration(text)
    # Only the complete, validated declaration and its own restrictions qualify.
    # A time word in the fact plus a cloud ban is not a global history withdrawal.
    if note and not (target or data.get("parent") or data.get("replace")):
        return remember(
            ledger,
            book.principal,
            note,
            command.request_id,
            anchor,
            zone.key,
            int(book.clock.now().timestamp()),
        )
    tasks = ledger.candidates(book.principal, text, target)
    clauses = [s.strip() for s in split(text) if s.strip(" ，,。")]
    if not 1 <= len(clauses) <= 8:
        raise ValueError("invalid_command")
    # A quote or a hypothetical must not revoke an actual conversation.
    scope = ""
    if limit in (Restriction.HISTORY, Restriction.REFERENCE):
        reference = data.get("parent") or data.get("replace")
        if CONDITIONAL.search(text):
            limit = Restriction.LOCAL
        elif reference or limit is Restriction.HISTORY:
            scope = (
                _seal_history(ledger, book.principal, str(reference) if reference else None) or ""
            )
            limit = Restriction.HISTORY if scope else Restriction.REFERENCE
    proposals = []
    for clause in clauses:
        if limit and restriction(clause):
            continue
        try:
            proposals.append(propose(clause, anchor, zone, tasks, target, revision))
        except ValueError, OverflowError:
            proposals.append(
                Proposal("clarify", "时间不明确或已超出窗口，请用日期和 24 小时时刻。")
            )
    if limit:
        proposals = [p for p in proposals if p.kind not in ("chat", "suggest")]
        proposals.insert(0, Proposal("protected", scope + limit.value))
    touched = [p.task.target for p in proposals if p.task and p.kind != "query"]
    parts = []
    questions = []
    for item in proposals:
        if item.kind == "suggest":
            if len(proposals) != 1 or target or data.get("parent"):
                item = Proposal("clarify", "请单独说明拟提醒的时间和事项，未执行。")
            else:
                questions.append(item.text)
                item = Proposal("suggest", "拟提醒 · 仅供核对，尚未登记。")
        if item.kind == "query" and item.task:
            item = Proposal("query", task=ledger.reminder(Key(book.principal, item.task.target)))
        if item.task and touched.count(item.task.target) > 1:
            item = Proposal("clarify", "同一委托有多项更改，请确认要采用哪一项。")
        if item.kind == "chat":
            questions.append(item.text)
        parts.append(apply_part(book, ledger, session, uuid4().hex, item, anchor))
    return Turn(
        command.request_id,
        text,
        anchor,
        zone.key,
        int(book.clock.now().timestamp()),
        tuple(parts),
        "\n".join(questions),
        str(data["parent"]) if data.get("parent") else None,
    )
