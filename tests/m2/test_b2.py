import csv
import json
from collections import Counter
from datetime import datetime
from itertools import product
from pathlib import Path
from typing import cast
from zoneinfo import ZoneInfo

import pytest

from hestia_core.adapters.deepseek import meter, parse
from hestia_core.adapters.hermes import preview, resolve
from hestia_core.application.core import RequestConflict
from hestia_core.domain.conversation import MODEL, Attempt, Response, Usage, admissible
from hestia_core.domain.language import instant
from tests.m1.test_book import rows
from tests.support.b2 import CASES, Fake, opened, part_label, sample, say, view
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, T, action

DOCS = Path(__file__).resolve().parents[2] / "docs"


def test_malformed_model_reply_preserves_status_and_usage() -> None:
    assert parse(b"[]", 429) == Response(error="limited")
    assert parse(b"null", 200) == Response(error="model_mismatch")
    usage = {"prompt_tokens": 4, "completion_tokens": 2}
    no_choices: list[dict[str, str]] = []
    for choices in (
        None,
        "bad",
        no_choices,
        [None],
        [{"message": ["bad"], "finish_reason": "stop"}],
    ):
        raw = json.dumps({"model": MODEL, "usage": usage, "choices": choices}).encode()
        assert parse(raw, 200) == Response(usage=Usage(4, 2), error="invalid_response")


def test_b2_label_rejects_malformed_parts() -> None:
    assert part_label({"kind": "query", "target": "A"}) == "query:A"
    assert part_label({"kind": "chat", "target": None}) == "chat"
    assert part_label({"kind": "alarm", "target": "new-id"}) == "alarm"
    for invalid in (
        None,
        {"kind": "chat"},
        {"kind": 1, "target": "A"},
        {"kind": "chat", "target": 0},
    ):
        with pytest.raises(ValueError, match="invalid_part"):
            part_label(invalid)


@pytest.mark.asyncio
async def test_b2_first_pass(tmp_path: Path) -> None:
    assert len(CASES) == 24 and list(Counter(c[0] for c in CASES).values()) == [4] * 6
    for i, case in enumerate(CASES):
        model = Fake()
        async with opened(tmp_path / str(i), model) as chat:
            assert await sample(chat, case) == case[-1], i
            assert len(model.prompts) == int("chat" in case[-1]) + int(case[2] == "prior")
            if case[2] == "prior":
                assert len(model.prompts[-1].history) == 1
            if case[2] == "A" and case[-1] == "chat":
                assert not model.prompts[0].history
            if case[-1] == "alarm" and "截止" in case[1]:
                alarm = (await rows(chat.book))[0]
                assert alarm["title"] == "交材料"
                time = alarm["schedule"]
                assert time["deadline"] - time["due"] == 7200
                assert datetime.fromtimestamp(time["due"], ZoneInfo(time["zone"])).hour == 15
            if case[-1].startswith(("protected", "clarify")):
                assert [t["revision"] for t in await rows(chat.book)] == [1, 1]
    print("B2 controlled 24/24, duplicates idempotent")


def test_x3() -> None:
    with (DOCS / "review/X3-receipt.csv").open() as stream:
        expected = list(csv.DictReader(stream))
    actual = []
    for current, claim, scope, mode, copies in product(
        (0, 1), (0, 1), (0, 1), ("unknown", "zero", "known"), (1, 2)
    ):
        attempt = Attempt("a", "t", "g", "main", T, 5, 1, sent=True)
        accepted = False
        for _ in range(copies):
            accepted = admissible(current=bool(current), claim=bool(claim), scope=bool(scope))
            if mode != "unknown":
                units = 3 if mode == "known" else 0
                attempt = attempt.settle(1, Usage(units, 0), units, "TEST")
        actual.append(
            [
                str(x)
                for x in (
                    current,
                    claim,
                    scope,
                    mode,
                    copies,
                    int(accepted),
                    int(not accepted and bool(attempt.micros)),
                    "unknown" if attempt.micros is None else attempt.micros,
                    attempt.held,
                )
            ]
        )
    assert len(expected) == 48 and actual == [list(row.values()) for row in expected]
    print("X3 48/48; accepted=6, missed if dropped=14")


def test_hermes_vectors_and_differences() -> None:
    examples = json.loads((DOCS / "models/fixtures/21A-Hermes字段对照.json").read_bytes())
    for case in examples["aliases"]:
        assert resolve(case["config"], case["lookup"])[:2] == tuple(case["provider_model"])
    for case in examples["meters"]:
        if case["mode"] != "chat_completions":
            continue
        usage = meter(case["usage"])
        if case["hestia_expected"] == "valid_given_contract":
            assert usage and usage.total == 1200 and usage.cached == 400
        else:
            assert usage is None
    source = """model:
  provider: deepseek
  default: deepseek-flash
  base_url: https://api.deepseek.com
  api_mode: openai-chat
  api_key: SYNTHETIC-SECRET
  aliases:
    Test: deepseek/deepseek-flash
"""
    assert preview(source, "test")["selectable"]
    assert not preview(source.replace(".com", ".com.evil"), "")["selectable"]
    assert not preview(source + "model_aliases: {test: 'other/flash'}", "Test")["selectable"]
    assert "SYNTHETIC" not in str(preview(source, ""))
    for bad in [
        "model: {}\nmodel: {}",
        "model: !!python/object/new:test []",
        "x: &ref [*ref]",
        "[" * 30 + "]" * 30,
        "x" * 65537,
        "x: [",
    ]:
        with pytest.raises(ValueError, match="invalid_profile"):
            preview(bad, "")


@pytest.mark.asyncio
async def test_all_22c_target_states(tmp_path: Path) -> None:
    with (DOCS / "clients/fixtures/22C-输入目标对照.csv").open() as stream:
        cases = list(csv.DictReader(stream))
    assert len(cases) == 24
    for i, c in enumerate(cases):
        async with opened(tmp_path / str(i), Fake()) as chat:
            link = c["explicit_link"].removeprefix("reply_")
            utterance = {
                "standalone": "今天会下雨吗？",
                "name_A": "暂停交材料",
                "name_B": "暂停交报告",
                "ambiguous_control": "暂停它",
            }[c["annotated_intent"]]
            # Page is not on the wire.
            result = await sample(chat, ["", utterance, "" if link == "none" else link, ""])
            assert (
                result
                == {"new": "chat", "A": "pause:A", "B": "pause:B", "clarify": "clarify"}[
                    c["required_route"]
                ]
            )


@pytest.mark.asyncio
async def test_anchor_stale_revision_and_name_collision(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        clock = cast(FakeClock, chat.book.clock)
        clock.advance_wall(16 * 3600)
        data = say(chat, "r", "明天下午三点提醒我浇花")
        await chat.submit(USER, data)
        task = (await rows(chat.book))[0]
        assert task["schedule"]["anchor"] == T and task["wake"] == T + 86400 + 6 * 3600 + 54 * 60
        with pytest.raises(RequestConflict):
            await chat.submit(USER, data | {"text": "取消交材料"})
        await chat.submit(USER, say(chat, "pause", "暂停交材料"))
        await chat.submit(USER, say(chat, "stale", "取消它", target="A", revision=1))
        assert (await view(chat))["turns"][0]["parts"][0]["kind"] == "clarify"
        await chat.submit(USER, say(chat, "resume", "恢复它", target="A", revision=2))
        assert (await rows(chat.book))[-1]["revision"] == 3
        for i in range(51):
            await chat.book.handle(
                USER, action("memo", str(i), title="交报告" if i == 50 else "其他")
            )
        await chat.submit(USER, say(chat, "ambiguous", "取消交报告"))
        assert (await view(chat))["turns"][0]["parts"][0]["kind"] == "clarify"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "s",
    [
        "明天三点提醒我起床",
        "今天05:00提醒我起床",
        "明天下午三点提醒我交报告，两点截止",
        "如果可以；取消交材料",
        "取消交材料；暂停交材料",
        "帮我付款",
        "取消它",
        "把交材料改到明天25:30",
    ],
)
async def test_no_guess(s: str, tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        await chat.submit(USER, say(chat, "r", s))
        assert not chat.jobs
        assert [t["revision"] for t in await rows(chat.book)] == [1, 1]


def test_time_transition() -> None:
    zone = ZoneInfo("America/New_York")
    for month, day, text in [(3, 8, "02:30"), (11, 1, "01:30")]:
        with pytest.raises(ValueError, match="clock_transition"):
            instant(text, int(datetime(2026, month, day, tzinfo=zone).timestamp()), zone)


@pytest.mark.asyncio
async def test_speech_receipts_do_not_complete_or_rearm(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        await chat.submit(USER, say(chat, "k", "交材料知道了"))
        a = (await rows(chat.book))[-1]
        assert a["acknowledged"] and a["wake"] and a["status"] == "active"
        await chat.submit(USER, say(chat, "s", "交材料不用再提醒"))
        a = (await rows(chat.book))[-1]
        assert a["stopped"] and not a["wake"] and a["status"] == "active"
        await chat.submit(USER, say(chat, "c", "交材料已处理"))
        assert (await rows(chat.book))[-1]["status"] == "reported_done"
        await chat.submit(USER, say(chat, "q", "查看交材料"))
        assert "本人报告已完成" in (await view(chat))["turns"][0]["parts"][0]["label"]
        await chat.submit(USER, say(chat, "one", "十分钟后提醒我喝水，下午五点截止，一次就好"))
        assert (await rows(chat.book))[0]["once"]
        await chat.submit(USER, say(chat, "ctrl", "取消交报告"))
        assert (await rows(chat.book))[-2]["status"] == "cancelled"
