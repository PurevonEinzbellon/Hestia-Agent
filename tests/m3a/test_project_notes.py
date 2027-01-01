"""Only explicit, standalone, bounded project statements are long-term notes."""

from pathlib import Path

import pytest

from hestia_core.domain.memory import declaration, experience_summary, fact_key
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, manage, page
from tests.support.b2 import Fake, idle, opened, say, view

NOTES = (
    "我的项目叫Blue Finch",
    "我希望图标颜色更明亮",
    "我选了Sketch-1.6作为制图工具",
    "我会在开会前手动打开白板",
    "我已完成蓝图校对",
    "我的平板保持横屏",
    "我更看重的是兼容性而不是速度",
    "我可以接受先画线稿再上色",
    "我希望先确认配色",
    "我希望修正的是缩放比例",
    "我希望版面根据窗口宽度切换",
)


@pytest.mark.asyncio
async def test_project_notes_require_explicit_retention_and_stay_local(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        for i, fact in enumerate(NOTES):
            assert experience_summary(fact) is None
            cmd = say(chat, f"save-{i}", "记住：" + fact + "，别主动提，仅限本机")
            result = await call(api, cmd)
            assert result["ok"] and result == await call(api, cmd)
        items = await page(api)
        assert [x["fact"] for x in reversed(items)] == list(NOTES)
        assert all(x["cloud_blocked"] and x["proactive_blocked"] for x in items)
        assert all(x["reason"] == "explicit" and not x["cloud_authorized"] for x in items)
        await idle(chat)
        assert not model.before.is_set() and not (await view(chat))["usage"]
        change = manage(items[-1], "correct", "change", text="我的项目叫白桦")
        assert (await call(api, change))["ok"]
    async with opened(tmp_path, seed=False) as chat:
        saved = (await page(endpoint(chat, tmp_path)))[-1]
        assert saved["revision"] == 2 and saved["fact"] == "我的项目叫白桦"
        assert saved["cloud_blocked"] and saved["proactive_blocked"]


@pytest.mark.parametrize(
    "line",
    (
        "我的项目叫",
        "我的项目叫晨星并删除记录",
        "我的项目叫晨星但禁用问答",
        "我的项目叫晨星还要传出去",
        "我的项目叫“白桦”",
        "我希望你把白板打开",
        "我希望你以后更主动",
        "我希望朋友来得更早",
        "我希望页面更简单，明天提醒我",
        "我希望页面更简单但不要保存",
        "我选了如果有空作为项目",
        "我选了画笔作为工具并发送文件",
        "我会在结束后手动打开它",
        "我会在下课前打开投影，算了",
        "我已完成了",
        "我已完成草图吗",
        "我已完成草图再帮我发出去",
        "我已完成草图并上传",
        "我已完成草图就发出去",
        "我已完成草图只是问问",
        "我可以接受你明天告诉我",
        "我更看重速度而不是兼容性但不许记录",
        "我希望先确认同事的联系方式",
        "我更看重记录而不是停用问答",
        "我的同事保持沉默",
        "我的同桌保持安静",
        "我希望先确认文件再发给小张",
        "我已完成草图发给小王",
        "我已完成任务先给大家发邮件",
        "我的项目叫蓝图到时候记得发我",
        "我的项目叫蓝图算了",
        "我第一次自己把它做成了",
        "我第一次自己把你说的做成了",
    ),
)
def test_not_a_project_fact(line: str) -> None:
    assert declaration("记住：" + line) is None
    assert experience_summary(line) is None


def test_project_note_still_rejects_credentials() -> None:
    with pytest.raises(ValueError, match="credential_in_speech"):
        declaration("记住：我希望先确认密码")


def test_stricter_capture_does_not_change_legacy_identity() -> None:
    assert experience_summary("我第一次自己把它做成了") is None
    assert fact_key("我第一次自己把它做成了") == fact_key("第一次独立做成它")


@pytest.mark.asyncio
async def test_explicit_milestone_cannot_bypass_existing_ban(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "我第一次自己把陶笛做成了"))
        (item,) = await page(api)
        await call(api, manage(item, "disable", "stop", purpose="recall"))
        await call(api, say(chat, "b", "记住：我第一次自己把陶笛做成了"))
        (now,) = await page(api)
        assert now["memory_id"] == item["memory_id"] and now["recall_blocked"]
        assert now["reason"] == "explicit" and now["fact_source"] == "b"


@pytest.mark.asyncio
async def test_past_choice_and_last_time_question_with_chat_enabled(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "source", "记住：我选了琥珀色作为封面颜色"))
        for i, question in enumerate(("上次我选的封面是什么颜色？", "我上回说的封面颜色是什么？")):
            reply = await call(api, say(chat, f"query-{i}", question))
            answer = reply.get("memory_answer")
            assert isinstance(answer, dict) and answer["status"] == "supported"
            assert "琥珀色" in answer["text"]
        await idle(chat)
        assert not model.before.is_set() and not (await view(chat))["usage"]
