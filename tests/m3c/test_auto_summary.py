"""M3C: conservative local milestone summaries and an explicit off switch."""

from pathlib import Path
from typing import Any

import pytest

from hestia_core.domain.memory import experience_summary
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, manage, page
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import T


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("我第一次独立做成了蛋糕", "第一次独立做成蛋糕"),
        ("早安，今天第一次自己把蛋糕做成了，居然成功了！", "第一次独立做成蛋糕"),
        ("我终于完成了毕业设计。", "终于完成毕业设计"),
        ("我上周第一次通过了驾照考试！", "第一次通过驾照考试"),
    ],
)
def test_only_supported_milestones_receive_compact_summary(source: str, expected: str) -> None:
    assert experience_summary(source) == expected


@pytest.mark.parametrize(
    "source",
    [
        "早安，今天心情不错。",
        "我今天做了蛋糕，挺好吃。",
        "如果我第一次独立做成了蛋糕就好了。",
        "朋友说‘我第一次独立做成了蛋糕’。",
        "我朋友第一次独立做成了蛋糕。",
        "我第一次独立做成了蛋糕，但不要保存。",
        "我第一次独立做成了蛋糕，明天提醒我取件。",
        "我告诉你我第一次独立做成了蛋糕。",
        "我的密码是第一次独立做成了蛋糕。",
        "她第一次独立做成了蛋糕。",
    ],
)
def test_ambiguous_or_mixed_speech_is_not_summarized(source: str) -> None:
    assert experience_summary(source) is None


@pytest.mark.asyncio
async def test_one_local_summary_without_an_extra_model_request(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "milestone", "早安，今天第一次自己把蛋糕做成了，居然成功了！"))
        await idle(chat)
        (item,) = await page(api)
        assert item["fact"] == "第一次独立做成蛋糕"
        assert item["reason"] == "experience"
        assert item["source_id"] == item["fact_source"] == "milestone"
        assert item["source_at"] == item["recorded_at"] == T
        assert item["cloud_authorized"] is False and item["cloud_blocked"] is True
        assert len(model.prompts) == 1
        assert model.prompts[0].history == ()
        turn = (await view(chat))["turns"][0]
        assert [part["kind"] for part in turn["parts"]][-1] == "memory_saved"
        recall = await call(api, say(chat, "recall", "我之前说第一次独立做成了什么？"))
        answer = recall.get("memory_answer")
        assert isinstance(answer, dict)
        answer_text = answer.get("text")
        assert answer.get("status") == "supported" and isinstance(answer_text, str)
        assert "经历摘要" in answer_text and "蛋糕" in answer_text
        assert "明确保存" not in answer_text
        assert len(model.prompts) == 1


@pytest.mark.asyncio
async def test_capture_toggle_is_durable_and_does_not_disable_explicit_memory(
    tmp_path: Path,
) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        toggle: dict[str, Any] = {
            "kind": "memory_capture",
            "request_id": "off",
            "occurred_at": T,
            "enabled": False,
        }
        receipt = await call(api, toggle)
        effect = receipt.get("receipt")
        assert isinstance(effect, dict)
        assert effect.get("kind") == "memory_capture_receipt"
        assert effect.get("enabled") is False
        assert await call(api, toggle) == receipt
        assert (await call(api, say(chat, "ordinary", "我第一次独立做成了蛋糕")))["ok"]
        assert not await page(api)
        assert (await call(api, say(chat, "explicit", "记住我第一次独立做成了蛋糕")))["ok"]
        assert len(await page(api)) == 1

    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        listing = await call(api, {"kind": "memory_list", "offset": 0})
        assert listing["automatic_capture"] is False
        await call(api, say(chat, "again", "我终于完成了毕业设计"))
        assert len(await page(api)) == 1


@pytest.mark.asyncio
async def test_duplicate_source_and_duplicate_summary_do_not_add_records(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        data = say(chat, "same", "我第一次独立做成了蛋糕")
        receipt = await call(api, data)
        assert await call(api, data) == receipt
        await call(api, say(chat, "repeat", "我第一次独立做成了蛋糕"))
        (item,) = await page(api)
        assert item["source_id"] == "same"


@pytest.mark.asyncio
async def test_linked_or_replacement_input_is_not_an_automatic_source(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "linked", "我第一次独立做成了蛋糕", parent="missing"))
        await call(api, say(chat, "targeted", "我第一次独立做成了饼干", target="A", revision=1))
        assert not await page(api)


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_first", [False, True])
async def test_one_milestone_across_templates_and_controls(
    tmp_path: Path, explicit_first: bool
) -> None:
    automatic = "早安，今天第一次自己把陶杯做成了，居然成功了！"
    explicit = "记住：我第一次独立做成了陶杯，但别主动提"
    first, second = (explicit, automatic) if explicit_first else (automatic, explicit)
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "first", first))
        (original,) = await page(api)
        await call(api, manage(original, "disable", "stop", purpose="recall"))
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        cmd = say(chat, "second", second)
        response = await call(api, cmd)
        assert response == await call(api, cmd)
        (current,) = await page(api)
        assert current["memory_id"] == original["memory_id"] and current["reason"] == "explicit"
        assert current["proactive_blocked"] and current["recall_blocked"]
        assert current["fact"] == "我第一次独立做成了陶杯"
        if not explicit_first:
            assert current["cloud_blocked"] and current["fact_source"] == "second"
        await call(api, say(chat, "third", explicit))
        assert await page(api) == [current]
        await call(api, say(chat, "different", "我第一次独立做成了陶碗"))
        assert len(await page(api)) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("compact", [True, False])
async def test_summary_is_editable_without_typing_grammar(tmp_path: Path, compact: bool) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "我第一次独立做成了陶杯"))
        (item,) = await page(api)
        assert item["edit_text"] == "我第一次独立做成了陶杯"
        replacement = item["fact" if compact else "edit_text"].replace("陶杯", "木碗")
        result = await call(api, manage(item, "correct", "change", text=replacement))
        assert result["ok"]
        (current,) = await page(api)
        assert current["fact"] == "我第一次独立做成了木碗" and current["revision"] == 2
        reply = await call(api, say(chat, "q", "我之前说第一次独立做成了什么？"))
        answer = reply["memory_answer"]
        assert isinstance(answer, dict) and "木碗" in str(answer) and "你我" not in str(answer)
        assert "陶杯" not in str(answer)
        assert not (
            await call(api, manage(current, "correct", "bad", text="第一次做成同学的蛋糕"))
        )["ok"]
        await call(api, say(chat, "repeat", "我第一次独立做成了木碗"))
        assert await page(api) == [current]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fact",
    [
        "我同事小夏参加长跑比赛",
        "我同学小夏收藏黑胶",
        "我家猫叫",
        "我收藏",
        "我准备给妈妈买",
        "我数学考试改到",
        "我准备给妈妈买礼物并提醒我明天出门",
        "我收藏他人的照片",
        "我家狗叫小黑请别记",
        "我准备给妈妈买绿萝了吗",
        "我数学考试改到同学说的时间",
        "我妹妹的数学考试改到周五九点",
        "我爸爸考试改到明天",
        "我邻居的考试改到周一",
        "我室友考试改到周五",
        "我准备给妈妈买一盆花；不要外发并帮我下单",
    ],
)
async def test_new_self_grammar_does_not_authorize_other_facts(tmp_path: Path, fact: str) -> None:
    fake = Fake()
    async with opened(tmp_path, fake, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "deny", "记住：" + fact))
        await idle(chat)
        assert not await page(api) and not fake.prompts


@pytest.mark.asyncio
async def test_aspect_marker_is_not_a_character_of_the_saved_object(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "我第一次完成了了解海洋课程"))
        (item,) = await page(api)
        assert item["edit_text"] == "我第一次完成了了解海洋课程"
        await call(api, say(chat, "b", "记住：我首次完成了了解海洋课程"))
        (promoted,) = await page(api)
        assert promoted["memory_id"] == item["memory_id"] and promoted["reason"] == "explicit"
        await call(api, say(chat, "c", "我第一次完成了解海洋课程"))
        assert len(await page(api)) == 2
