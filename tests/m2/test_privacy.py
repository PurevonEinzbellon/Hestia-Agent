"""M2.1: one protected submission must not turn into an ordinary model request."""

import asyncio
from dataclasses import replace
from pathlib import Path

import pytest

from hestia_core.adapters.deepseek import payload
from hestia_core.application.ports import Ledger
from hestia_core.domain.control import Key
from hestia_core.domain.conversation import Prompt, Response, Usage
from tests.m1.test_book import rows
from tests.m2.test_authority import retry
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import USER

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "text",
    [
        "不要发到网上；我第一次做成了蛋糕",
        "别传出去；我第一次做成了蛋糕",
        "我第一次做成了蛋糕。千万别把这件事往外说",
        "不准放到互联网上，谈谈茶文化",
        "不要发 到 网 上\n明天下午三点叫我取件",
        "别把内容发出去，另外介绍一下春天",
        "请勿对外透露；合成资料",
        "别跟别人说；我做成了蛋糕",
        "只给你看。谈谈茶文化",
        "这件事要保密；谈谈茶文化",
        "不许那样处理；谈谈茶文化",
        "帮我别声张；合成内容",
        "请帮我别通知任何人；合成内容",
        "以前说过的你忘了那次吧",
        "我说的事，别声张；合成内容",
        "先不要按那样处理。还有一件事，讲个笑话",
        "不需要给旁人看；合成内容",
        "这件事请你别往外讲；合成内容",
        "请不要转发；合成内容",
        "别把这件事分享出去；合成内容",
        "不要公开这件事；合成内容",
        "关于我上次的经历，请保密",
        "这件事先别公开；拟提醒：明天下午三点叫我取件",
    ],
)
async def test_whole_submission_stops_before_any_attempt(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        data = say(chat, "s", text)
        receipt = await chat.submit(USER, data)
        assert await chat.submit(USER, data) == receipt
        await idle(chat)
        state = await view(chat)
        assert not model.before.is_set() and not state["usage"]
        assert state["turns"][0]["status"] == "local"
        assert "未发" in state["turns"][0]["parts"][0]["label"]
        assert len(await rows(chat.book)) == 2
    # This guard must also apply to previously admitted text, not only new says.
    for prompt in (Prompt(text), Prompt("继续", ((text, "旧答"),))):
        with pytest.raises(ValueError, match="restricted_context"):
            payload(prompt)


@pytest.mark.parametrize("text", ["忘了那次", "请你忘了这件事吧", "就忘了刚才的事吧"])
@pytest.mark.parametrize("before", [True, False])
async def test_forget_link_rejects_reuse_and_late_reply(
    tmp_path: Path, text: str, before: bool
) -> None:
    model = Fake(Response("合成前答", Usage(2, 1)), Response("迟到答复", Usage(8, 2)))
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "root", "上次做了蛋糕"))
        await idle(chat)
        model.before.clear()
        model.sent.clear()
        (model.ready if before else model.release).clear()
        await chat.submit(USER, say(chat, "wait", "细说", parent="root"))
        await asyncio.wait_for((model.before if before else model.sent).wait(), 2)
        await chat.submit(USER, say(chat, "stop", text, parent="root"))
        model.ready.set()
        model.release.set()
        await idle(chat)
        state = await view(chat)
        assert len(state["usage"]) == 2
        assert state["usage"][0]["usage"]["prompt"] == (0 if before else 8)
        assert "未删除" in state["turns"][0]["parts"][0]["label"]
        assert not state["turns"][2]["binding"] and "迟到答复" not in str(state)
        assert state["turns"][1]["status"] == "revoked"
        await chat.submit(USER, say(chat, "again", "接着说", parent="root"))
        await idle(chat)
        assert (await view(chat))["turns"][0]["reason"] == "context"
        assert len(model.prompts) == (1 if before else 2)


@pytest.mark.parametrize("link", [None, "not-a-turn"])
async def test_ambiguous_forget_clarifies_locally_without_guessing(
    tmp_path: Path, link: str | None
) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "第一段合成内容"))
        await idle(chat)
        await chat.submit(USER, say(chat, "b", "第二段合成内容"))
        await idle(chat)
        cmd = say(chat, "m", "忘了那次；暂停交材料；谈谈茶文化")
        if link:
            cmd["parent"] = link
        await chat.submit(USER, cmd)
        await idle(chat)
        turns = (await view(chat))["turns"]
        assert "引用" in turns[0]["parts"][0]["label"]
        assert all(t["binding"] for t in turns[1:])
        assert len(model.prompts) == 2 and (await rows(chat.book))[-1]["paused"]


@pytest.mark.parametrize(
    "text",
    [
        "记住这件事，但别主动提",
        "请你别再主动聊那次",
        "以后不要主动说起这件事",
        "记住，但别主动聊",
        "记住这段关于模型的讨论，但别主动提",
        "以后别主动聊互联网",
    ],
)
async def test_topic_preference_is_not_a_history_withdrawal(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "old", "上次做了蛋糕"))
        await idle(chat)
        for req, target in (("one", {}), ("two", {"parent": "old"})):
            await chat.submit(USER, say(chat, req, text, **target))
            await idle(chat)
            state = await view(chat)
            label = state["turns"][0]["parts"][0]["label"]
            assert "未发" in label and "主动" in label and "不支持" in label
            assert state["turns"][-1]["binding"] == chat.grants["main"].id
            assert len(state["usage"]) == 1
        await chat.submit(USER, say(chat, "continue", "请继续", parent="old"))
        await idle(chat)
        assert len(model.prompts) == 2 and model.prompts[-1].history == (
            ("上次做了蛋糕", "合成答复"),
        )


@pytest.mark.parametrize(
    "text",
    [
        "如果我说忘了那次",
        "她说“忘了那次”",
        "不要忘了那次",
        "别把这件事忘了",
        "忘了那次吗？",
        "你忘了那次吗",
        "能帮我忘了那次吗？",
    ],
)
async def test_negation_or_quotation_does_not_seal(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "来个故事"))
        await idle(chat)
        await chat.submit(USER, say(chat, "b", text, parent="a"))
        await idle(chat)
        state = await view(chat)
        assert state["turns"][-1]["binding"] and len(state["usage"]) == 1


@pytest.mark.parametrize(
    "text",
    [
        "别开玩笑。介绍茶文化",
        "我忘了那次的比分，你能帮我分析吗？",
        "介绍网络的发展",
        "分别介绍两个模型",
        "先别分析，听我说",
        "别开玩笑。介绍一下互联网的历史",
        "什么是保密协议？",
        "不用安慰。讲讲神经网络模型",
    ],
)
async def test_normal_speech_is_not_a_privacy_control(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", text))
        await idle(chat)
        assert len(model.prompts) == 1 and (await view(chat))["turns"][0]["status"] == "answered"


async def test_legacy_failed_turn_cannot_bypass_on_retry_or_backup(tmp_path: Path) -> None:
    main, backup = Fake(Response(error="limited")), Fake()
    async with opened(tmp_path, main) as chat:
        await chat.configure(USER, chat.epoch, "backup", backup)
        await chat.submit(USER, say(chat, "a", "合成旧问题"))
        await idle(chat)
        failed = (await view(chat))["turns"][0]

        def restore(ledger: Ledger) -> None:
            prior = ledger.turn(Key(chat.owner, "a"))
            assert prior
            ledger.save_turn(
                chat.owner, replace(prior, text="别传出去；合成旧问题", status="failed")
            )

        for kind, role in (("retry", "main"), ("switch_once", "backup")):
            await chat.book.store.transaction(restore)
            await chat.submit(USER, retry(failed, chat.grants[role].id, kind, kind))
            await idle(chat)
            state = await view(chat)
            assert state["turns"][0]["reason"] == "context" and len(state["usage"]) == 1
        assert not backup.prompts and len(main.prompts) == 1


async def test_unknown_denial_preserves_independent_local_controls(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        data = say(chat, "p", "不许那样处理；记下买茶；暂停交材料；介绍茶文化")
        await chat.submit(USER, data)
        await idle(chat)
        state = await view(chat)
        assert "请说明" in state["turns"][0]["parts"][0]["label"]
        assert not state["usage"] and not model.prompts
        tasks = await rows(chat.book)
        assert len(tasks) == 3 and tasks[0]["title"] == "买茶" and tasks[-1]["paused"]


async def test_known_task_negation_is_not_a_blanket_privacy_control(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "n", "不要取消交材料；介绍茶文化"))
        await idle(chat)
        assert len(model.prompts) == 1 and model.prompts[0].question == "介绍茶文化"
        assert all(task["status"] == "active" for task in await rows(chat.book))


async def test_new_submission_policy_is_not_a_blanket_withdrawal(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "root", "介绍茶文化"))
        await idle(chat)
        await chat.submit(USER, say(chat, "private", "别传出去；我上次第一次做了蛋糕"))
        await idle(chat)
        state = await view(chat)
        assert state["turns"][-1]["binding"] and len(state["usage"]) == 1
        await chat.submit(USER, say(chat, "next", "继续", parent="root"))
        await idle(chat)
        assert model.prompts[-1].history == (("介绍茶文化", "合成答复"),)


@pytest.mark.parametrize("before", [True, False])
async def test_newly_restricted_original_invalidates_unchanged_prompt(
    tmp_path: Path, before: bool
) -> None:
    model = Fake(Response("前答", Usage(2, 1)), Response("迟到的正文", Usage(7, 2)))
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "old", "合成内容"))
        await idle(chat)
        model.before.clear()
        model.sent.clear()
        (model.ready if before else model.release).clear()
        await chat.submit(USER, say(chat, "reply", "继续", parent="old"))
        await asyncio.wait_for((model.before if before else model.sent).wait(), 2)

        def reclassify(ledger: Ledger) -> None:
            old = ledger.turn(Key(chat.owner, "old"))
            assert old
            ledger.save_turn(chat.owner, replace(old, text="不要发到网上；合成内容"))

        await chat.book.store.transaction(reclassify)
        model.ready.set()
        model.release.set()
        await idle(chat)
        state = await view(chat)
        assert state["turns"][0]["reason"] == "context" and "迟到的正文" not in str(state)
        assert state["usage"][0]["usage"]["prompt"] == (0 if before else 7)
        assert len(model.prompts) == (1 if before else 2)


@pytest.mark.parametrize(
    "line",
    [
        "我把伞忘了",
        "我昨天把文件忘了",
        "我把这件事忘记了",
        "我又把伞忘掉了",
        "昨天我忘记这件事了",
        "很久以前我就遗忘了他的名字",
        "你忘掉那件事了吗？",
        "出门太急，把文件忘了",
        "把伞忘了",
        "忘记带伞了",
        "遗忘是正常现象",
        "忘掉了那件事",
        "我不希望你忘掉这个",
        "不小心，把雨伞忘掉了",
        "别提了…今天糟透了",
        "别提了呀",
        "别提了？",
        "别提了，今天真累",
        "我今天累得不想再提了",
        "今天有点累",
    ],
)
async def test_ordinary_lapse_does_not_seal_unrelated_conversations(
    tmp_path: Path, line: str
) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        for ident, text in [("a", "想学烘焙"), ("b", "聊聊风筝"), ("aside", line)]:
            await chat.submit(USER, say(chat, ident, text))
            await idle(chat)
        for parent, question in [("a", "想学烘焙"), ("b", "聊聊风筝")]:
            await chat.submit(USER, say(chat, "resume-" + parent, "接着说", parent=parent))
            await idle(chat)
            assert model.prompts[-1].history == ((question, "合成答复"),)


@pytest.mark.parametrize(
    "line",
    [
        "请你把之前的对话忘了",
        "把这件事忘了吧",
        "请你把之前的事情忘掉",
        "希望你忘掉我的旧对话",
        "请遗忘之前那段话",
        "请忘记蛋糕的事",
        "忘掉我做蛋糕这件事",
        "把那段对话忘掉",
        "我希望你忘掉这些",
        "请把蛋糕忘掉",
        "别再提起刚才的对话",
        "我把伞忘了；忘掉旧对话",
        "刚才那段话，请你忘记吧",
        "我忘记这件事了。请忘掉上次的对话",
    ],
)
async def test_explicit_withdrawal_still_seals_old_conversation(tmp_path: Path, line: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "root", "想学烘焙"))
        await idle(chat)
        await chat.submit(USER, say(chat, "stop", line))
        await idle(chat)
        assert len(model.prompts) == 1
        assert not (await view(chat))["turns"][-1]["binding"]
