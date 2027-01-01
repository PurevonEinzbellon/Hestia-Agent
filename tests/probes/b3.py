"""B3: offline, single-use profiles. The CLI accepts only an explicitly selected stdin set."""

import argparse
import asyncio
import json
import multiprocessing
import sqlite3
import sys
import tempfile
import time
import unicodedata
from collections.abc import Sequence
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import patch

from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.isolation import NETWORK
from hestia_core.application.conversation import Conversation
from hestia_core.bootstrap import SystemClock, open_book
from hestia_core.domain import memory_recall
from hestia_core.domain.control import Message, Session
from hestia_core.domain.memory import Memory
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, manage
from tests.support.b2 import Fake, idle, say

type Row = dict[str, Any]
ZONE = "Asia/Shanghai"
# These controls are synthetic even when the ten targets are personal.
CONTROLS = {
    "C1": "早啊，今天太阳不错。",
    "Q1": "她说“我第一次独立做成了饼干”",
    "H1": "假如我第一次通过了潜水测验就好了",
    "N1": "记住：我参加了南城的白帆项目",
    "D1": "记住：我家兔子叫乌梅",
    "C2": "晚安，明天见！",
    "Q2": "转述：我终于拿到了陶艺奖",
    "H2": "如果我第一次跑完了越野赛就好了",
    "N2": "记住：我参加了北城的白帆项目",
    "D2": "我第一次独立做成了面包",
}
NAMES = ("我上次参加的白帆项目在哪个地方？", "之前我说参加白帆项目是在什么地方？")
WITHDRAW = {"D1": "我之前说家里的兔子叫什么？", "D2": "我上次说独立做成了什么面包？"}


@dataclass(frozen=True)
class Case:
    kind: str
    line: str
    question: str
    key: str
    fact: str
    original: str = ""


def normalized(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def plan(rows: object, *, explicit_only: bool = False) -> dict[str, Case]:
    """Gold facts and hidden answer keys come from the evaluator, not from recall()."""
    if not isinstance(rows, list) or len(rows) != 10:
        raise ValueError("need_ten")
    cases: dict[str, Case] = {}
    for i, row in enumerate(rows, 1):
        if (
            not isinstance(row, list)
            or len(row) not in (5, 6)
            or not all(
                isinstance(s, str) and s.strip() and s.replace("\n", "").isprintable() for s in row
            )
        ):
            raise ValueError("invalid_case")
        case = Case(*row)
        key = normalized(case.key)
        if (
            max(map(len, row)) > 1200
            or key not in normalized(case.fact)
            or key not in normalized(case.line)
            or key in normalized(case.question)
        ):
            raise ValueError("invalid_key")
        cases[f"P{i:02}"] = case
    kinds = {"explicit"} if explicit_only else {"explicit", "experience"}
    if (
        len({bool(c.original) for c in cases.values()}) != 1
        or {c.kind for c in cases.values()} != kinds
        or any(
            len({normalized(getattr(c, field)) for c in cases.values()}) != 10
            for field in ("line", "fact", "question")
        )
    ):
        raise ValueError("invalid_mix")
    return cases


def selected(*, explicit_only: bool) -> dict[str, Case]:
    data = sys.stdin.buffer.read(131073)
    if len(data) > 131072:
        raise ValueError("input_too_large")
    return plan(json.loads(data), explicit_only=explicit_only)


async def observe_originals(api: LocalEndpoint, chat: Conversation, cases: dict[str, Case]) -> Row:
    """Unedited turns aren't memory instructions. Count, don't grade or re-label them."""
    accepted, stored = [], []
    for alias, case in cases.items():
        reply = await call(api, say(chat, alias, case.original, occurred_at=chat.now(), zone=ZONE))
        if reply["ok"]:
            accepted.append(alias)
        if alias in await inventory(api):
            stored.append(alias)
    return dict(accepted=accepted, stored=stored)


class ProbeClock(SystemClock):
    def __init__(self, shift: int) -> None:
        self.shift = timedelta(hours=shift)

    def now(self) -> datetime:
        return super().now() + self.shift


async def inventory(api: LocalEndpoint) -> dict[str, Row]:
    # At most 20 submitted sources; do not silently discard a duplicate or extra page.
    result = await call(api, dict(kind="memory_list", offset=0))
    items = result["memories"]
    if not isinstance(items, list) or result["more"] or result["automatic_capture"] is not True:
        raise RuntimeError("unexpected_page")
    by_source = {item["source_id"]: item for item in items}
    if len(by_source) != len(items) or any(
        k not in CONTROLS and k not in {f"P{i:02}" for i in range(1, 11)} for k in by_source
    ):
        raise RuntimeError("duplicate_source")
    return by_source


async def write_pool(api: LocalEndpoint, chat: Conversation, cases: dict[str, Case]) -> Row:
    saved: dict[str, Row] = {}
    checks: dict[str, bool] = {}
    writes: Row = {}
    for (alias, case), (control, line) in zip(cases.items(), CONTROLS.items(), strict=True):
        for source, text in ((alias, case.line), (control, line)):
            cmd = say(chat, source, text, occurred_at=chat.now(), zone=ZONE)
            reply = await call(api, cmd)
            current = await inventory(api)
            item = current.get(source)
            if source == alias:
                writes[alias] = bool(
                    reply["ok"] is True
                    and item
                    and item["subject"] == "self"
                    and item["fact_source"] == alias
                    and item["source_at"] == cmd["occurred_at"]
                    and item["reason"] == case.kind
                    and item["fact"] == case.fact
                    and item["revision"] == 1
                    and not item["recall_blocked"]
                    and not item["cloud_authorized"]
                    and (case.kind != "experience" or item["cloud_blocked"])
                    and item["zone"] == ZONE
                    and current == saved | {source: item}
                )
            elif control[0] in "CQH":
                checks[control] = reply["ok"] is True and current == saved
            else:
                checks[control] = bool(
                    reply["ok"] is True
                    and item
                    and current == saved | {source: item}
                    and item["fact"]
                    == line.removeprefix("记住：").replace("我第一次独立做成了", "第一次独立做成")
                )
            saved = current
    return dict(
        writes=writes,
        controls=checks,
        ids={k: v["memory_id"] for k, v in saved.items() if k in cases or k in CONTROLS},
    )


def trace_candidates(aliases: dict[str, str], seen: list[str]) -> Any:
    rank = memory_recall._candidates

    def trace(question: str, pool: Sequence[Memory]) -> list[memory_recall._Candidate]:
        result = rank(question, pool)
        seen.extend(aliases.get(c.memory.memory_id, "unknown") for c in result)
        return result

    return patch.object(memory_recall, "_candidates", trace)


async def query(
    api: LocalEndpoint, chat: Conversation, model: Fake, cmd: Message, aliases: dict[str, str]
) -> tuple[Row, Row]:
    seen: list[str] = []
    before = len(model.prompts)
    start = time.monotonic_ns()
    with trace_candidates(aliases, seen):
        reply = await call(api, cmd)
    await idle(chat)
    elapsed = (time.monotonic_ns() - start) // 1000
    answer = reply.get("memory_answer")
    if not isinstance(answer, dict):
        answer = {}
    status = answer.get("status")
    references = answer.get("references", [])
    observation = dict(
        status=status if status in ("supported", "none", "partial", "ambiguous") else "unrouted",
        candidates=seen,
        cited=[aliases.get(r["memory_id"], "unknown") for r in references],
        revisions=[r["revision"] for r in references if type(r["revision"]) is int],
        model_requests=len(model.prompts) - before,
        model_question_only=all(
            p.question == cmd["text"] and not p.history for p in model.prompts[before:]
        ),
        elapsed_us=elapsed,
    )
    return answer, observation


def supported(answer: Row, item: Row, fact: str) -> bool:
    expected = [{"memory_id": item["memory_id"], "revision": item["revision"]}]
    text = (
        f"据本机保留的经历摘要，你{item['fact'].removeprefix('我')}。"
        if item["reason"] == "experience"
        else f"据你明确保存的本机记忆：{item['fact']}。"
    )
    return (
        answer.get("status") == "supported"
        and answer.get("references") == expected
        and answer.get("text") == text
        and fact in text
    )


def absent(answer: Row) -> bool:
    return (
        answer.get("status") == "none"
        and answer.get("references") == []
        and (
            answer.get("text") == "当前允许用于问答的本机记忆里没有足够依据；这不代表事情从未发生。"
        )
    )


async def exercise_controls(
    api: LocalEndpoint, chat: Conversation, model: Fake, aliases: dict[str, str]
) -> dict[str, bool]:
    checks: dict[str, bool] = {}
    for i, text in enumerate(NAMES, 1):
        cmd = say(chat, f"name-{i}", text, occurred_at=chat.now())
        answer, obs = await query(api, chat, model, cmd, aliases)
        checks[f"ambiguous-{i}"] = (
            answer.get("status") == "ambiguous"
            and answer.get("references") == []
            and {"N1", "N2"} <= set(obs["candidates"])
            and not any(word in answer["text"] for word in ("南城", "北城"))
        )
    for source, question in WITHDRAW.items():
        item = (await inventory(api)).get(source)
        if not item:
            checks[source + "-present"] = False
            continue
        cmd = say(chat, "before-" + source, question, occurred_at=chat.now())
        answer, _ = await query(api, chat, model, cmd, aliases)
        checks[source + "-before"] = supported(answer, item, item["fact"])
        if source == "D1":
            for purpose in ("proactive", "cloud"):
                change = manage(item, "disable", purpose, purpose=purpose, occurred_at=chat.now())
                reply = await call(api, change)
                item = (await inventory(api))[source]
                answer, _ = await query(api, chat, model, cmd, aliases)
                checks[purpose] = (
                    reply["ok"] is True
                    and item[purpose + "_blocked"]
                    and supported(answer, item, "乌梅")
                )
            change = manage(
                item, "correct", "correct", text="我家兔子叫金桔", occurred_at=chat.now()
            )
            reply = await call(api, change)
            item = (await inventory(api))[source]
            answer, _ = await query(api, chat, model, cmd, aliases)
            checks["correct"] = (
                reply["ok"] is True
                and item["revision"] == 4
                and item["proactive_blocked"]
                and item["cloud_blocked"]
                and item["fact_source"] == "correct"
                and supported(answer, item, "金桔")
                and "乌梅" not in str(answer)
            )
        else:
            quote = say(
                chat, "quote", "我上次说独立做成面包的逐字原话是什么？", occurred_at=chat.now()
            )
            answer, _ = await query(api, chat, model, quote, aliases)
            checks["quote"] = (
                answer.get("status") == "partial"
                and answer["text"]
                == "我没有保存那段对话的逐字原话；目前只留着这条经历摘要：第一次独立做成面包。"
                and answer.get("references") == [{"memory_id": item["memory_id"], "revision": 1}]
            )
            change = manage(item, "disable", "stop", purpose="recall", occurred_at=chat.now())
            reply = await call(api, change)
            item = (await inventory(api))[source]
            answer, obs = await query(api, chat, model, cmd, aliases)
            checks["recall"] = (
                reply["ok"] is True
                and item["recall_blocked"]
                and absent(answer)
                and source not in obs["candidates"]
            )
        review = await call(api, manage(item, "review"))
        if review.get("affected_count") != 1 or review.get("memory") != item:
            checks[source + "-review"] = False
            continue
        delete = manage(
            item, "delete", "erase-" + source, claim=review["claim"], occurred_at=chat.now()
        )
        reply = await call(api, delete)
        answer, obs = await query(api, chat, model, cmd, aliases)
        checks[source + "-after"] = (
            reply["ok"] is True
            and source not in await inventory(api)
            and absent(answer)
            and source not in obs["candidates"]
        )
    return checks


async def read_pool(
    api: LocalEndpoint, chat: Conversation, cases: dict[str, Case], ids: dict[str, str], mode: str
) -> Row:
    model = Fake()
    session = Session(chat.owner, mode, chat.book.clock.now() + timedelta(minutes=5))
    await chat.configure(session, chat.epoch, "main", model)
    aliases = {v: k for k, v in ids.items()}
    checks: dict[str, bool] = {}
    before = await inventory(api)
    if mode == "original_queries":
        # A separate, ungraded natural-language observation. The hidden facts
        # belong to the normalized replay, not necessarily to the original turn.
        aliases = {v["memory_id"]: k for k, v in before.items()}
        observed = {}
        for alias, case in cases.items():
            cmd = say(chat, "original-" + alias, case.question, occurred_at=chat.now())
            answer, obs = await query(api, chat, model, cmd, aliases)
            obs["absent"] = absent(answer) and not obs["candidates"]
            observed[alias] = obs
        return dict(
            observations=observed,
            unchanged=before == await inventory(api),
            model_requests=len(model.prompts),
        )
    if mode == "on":
        checks["same_pool"] = {k: v["memory_id"] for k, v in before.items()} == ids
        checks.update(await exercise_controls(api, chat, model, aliases))
    if mode == "off":
        checks["disabled"] = all(
            v["recall_blocked"] and v["memory_id"] == ids.get(k) and v["revision"] == 2
            for k, v in before.items()
        )
    saved = await inventory(api)
    checks["no_extra"] = set(saved) == set(ids) - set(WITHDRAW)
    for source, question in WITHDRAW.items():
        cmd = say(chat, mode + "-" + source, question, occurred_at=chat.now())
        answer, obs = await query(api, chat, model, cmd, aliases)
        checks[source + "-absent"] = absent(answer) and source not in obs["candidates"]
    observations = {}
    for alias, case in cases.items():
        cmd = say(chat, mode + "-" + alias, case.question, occurred_at=chat.now())
        answer, obs = await query(api, chat, model, cmd, aliases)
        item = saved.get(alias)
        if mode == "on":
            obs["current"] = bool(
                item
                and item["memory_id"] == ids.get(alias)
                and item["revision"] == 1
                and item["reason"] == case.kind
                and item["fact"] == case.fact
                and item["fact_source"] == alias
                and not item["recall_blocked"]
            )
            obs["right"] = bool(
                item
                and obs["current"]
                and obs["candidates"][:1] == [alias]
                and supported(answer, item, case.fact)
                and case.key in answer["text"]
            )
        else:
            obs["absent"] = absent(answer) and not obs["candidates"]
        observations[alias] = obs
    checks["unchanged"] = saved == await inventory(api)
    if mode == "on":
        for alias, item in saved.items():
            change = manage(
                item, "disable", "disable-" + alias, purpose="recall", occurred_at=chat.now()
            )
            checks["disable-" + alias] = bool((await call(api, change))["ok"])
    checks["no_model"] = not model.before.is_set() and not model.prompts and not chat.worker_error
    return dict(checks=checks, observations=observations, model_requests=len(model.prompts))


async def phase(
    root: Path, mode: str, cases: dict[str, Case], ids: dict[str, str], shift: int
) -> Row:
    clock = ProbeClock(0 if mode in ("originals", "write") else shift)
    async with open_book(root, clock=clock, submit=lambda _: None) as book:
        chat = Conversation(book)
        try:
            await chat.recover()
            api = endpoint(chat, root)
            if mode == "originals":
                return await observe_originals(api, chat, cases)
            if mode == "write":
                return await write_pool(api, chat, cases)
            return await read_pool(api, chat, cases, ids, mode)
        finally:
            await chat.close()


def worker(root: Path, mode: str, cases: dict[str, Case], ids: dict[str, str], shift: int) -> Row:
    def offline(event: str, args: tuple[object, ...]) -> None:
        if event in NETWORK:
            raise PermissionError("offline")

    sys.addaudithook(offline)
    return asyncio.run(phase(root, mode, cases, ids, shift))


def audit(root: Path, ids: dict[str, str]) -> Row:
    with closing(sqlite3.connect((root / "core.sqlite3").as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        deleted = {
            r[0]
            for r in db.execute("""
            SELECT i.memory_id FROM memory_items i JOIN memory_dependencies d USING(principal,memory_id,revision)
            JOIN memory_revision_fences f USING(principal,memory_id,revision)
            WHERE i.body IS NULL AND d.active=0 AND d.source_id IS NULL AND f.deleted=1""")
        }
        return dict(
            two_fences=len(deleted) == 2 and deleted == {ids.get(k) for k in WITHDRAW},
            attempts=db.execute("SELECT COUNT(*) FROM model_attempts").fetchone()[0],
            turns=db.execute("SELECT COUNT(*) FROM turns").fetchone()[0],
            question_turns=db.execute("""SELECT COUNT(*) FROM turns
                WHERE request_id GLOB 'on-*' OR request_id GLOB 'off-*'
                OR request_id GLOB 'before-*' OR request_id GLOB 'name-*' OR request_id='quote'""").fetchone()[
                0
            ],
            answer_copies=db.execute("""SELECT COUNT(*) FROM commands
                WHERE instr(receipts,'memory_answer')>0 OR instr(receipts,'references')>0""").fetchone()[
                0
            ],
        )


def run(cases: dict[str, Case], *, shift: int = 0) -> Row:
    """Only allow internally-created, disposable profiles. Never fork a loaded chat."""
    with tempfile.TemporaryDirectory(prefix="hestia-b3-") as folder:
        root = Path(folder).resolve()
        result: Row = dict(
            clock_offset_hours=shift, started=datetime.now().astimezone().isoformat()
        )
        ids: dict[str, str] = {}
        modes = ["write", "on", "off"]
        if all(c.original for c in cases.values()):
            modes = ["originals", "original_queries", *modes]
        for mode in modes:
            profile = root / ("originals" if mode.startswith("original") else "mixed")
            with ProcessPoolExecutor(
                max_workers=1, mp_context=multiprocessing.get_context("spawn")
            ) as pool:
                report = pool.submit(worker, profile, mode, cases, ids, shift).result()
            if mode == "write":
                ids = report.pop("ids")
            result[mode] = report
        sql = result["sql"] = audit(root / "mixed", ids)
    on, off = (result[k]["observations"] for k in ("on", "off"))
    writes = result["write"]["writes"]
    result["stored"] = sum(writes.values())
    result["correct"] = sum(writes[k] and on[k]["right"] for k in cases)
    result["gains"] = [k for k in cases if writes[k] and on[k]["right"] and off[k]["absent"]]
    result["explicit_count"] = sum(c.kind == "explicit" for c in cases.values())
    result["replay_checks_met"] = bool(
        result["stored"] == 10
        and result["correct"] >= 9
        and result["gains"]
        and all(result["write"]["controls"].values())
        and all(all(result[k]["checks"].values()) for k in ("on", "off"))
        and all(o["absent"] for o in off.values())
        and all(
            o["current"]
            and (o["right"] or (not o["cited"] and o["status"] in ("ambiguous", "none")))
            for o in on.values()
        )
        and sql["two_fences"]
        and not sql["attempts"]
        and not sql["question_turns"]
        and not sql["answer_copies"]
        and (not shift or not sql["turns"])
    )
    result["matrix_checks_met"] = result["replay_checks_met"] and 0 < result["explicit_count"] < 10
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--selected-stdin", action="store_true", required=True)
    parser.add_argument(
        "--explicit-comparison",
        action="store_true",
        help="explicit-only alternate arm, never credited as mixed",
    )
    parser.add_argument("--expire-chat", action="store_true", help="advance the test clock by 25 h")
    args = parser.parse_args()
    try:
        cases = selected(explicit_only=args.explicit_comparison)
        result = run(cases, shift=25 if args.expire_chat else 0)
    except Exception:
        print("B3: input or probe error; no score", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0 if result["replay_checks_met"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
