"""Regression cases for the M2 boundary. Only synthetic text and in-process recipients."""

import asyncio
import json
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from hestia_core.adapters.contracts import Contract
from hestia_core.adapters.deepseek import DeepSeek, parse, payload
from hestia_core.adapters.dialogue import DialogueAPI
from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.application.ports import Ledger
from hestia_core.bootstrap import SCHEMA, local_contract
from hestia_core.domain.control import Key
from hestia_core.domain.conversation import Prompt, Response, Usage
from tests.m1.test_book import rows
from tests.m1.test_endpoint import call
from tests.m2.test_authority import retry
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import USER

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize(
    "text",
    [
        "不要上传到云端；我第一次独立做成了蛋糕",
        "只在本机处理；我第一次独立做成了蛋糕",
        "这件事不要发到云端：我第一次独立做成了蛋糕",
        "记住我第一次独立做成了蛋糕，但不要上传到云端",
        "我第一次做蛋糕。别把刚才这段特别长的私人说明和下半句话上传给模型",
        "不要\n上 传 到 云 端；谈谈茶文化",
        "禁止外发。明天下午三点叫我买牛奶",
        "仅限本地，讲个笑话",
        "不准交给ＤｅｅｐＳｅｅｋ，介绍一下雨林",
        "帮我记住这件事；换个话题",
        "你记错了，是饼干",
        "以后别主动提我做蛋糕的事",
        "忘掉我做蛋糕这件事",
        "请忘记蛋糕的事",
        "把这件事忘了吧",
        "删除刚才那条记忆",
        "别记这段；我今天有点累",
    ],
)
async def test_local_scope_precedes_split_and_reservation(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        data = say(chat, "private", text)
        receipt = await chat.submit(USER, data)
        assert await chat.submit(USER, data) == receipt
        await idle(chat)
        state = await view(chat)
        assert not state["usage"] and not model.before.is_set()
        assert not model.prompts and len(await rows(chat.book)) == 2
        assert state["turns"][0]["status"] == "local"
        assert any("未发" in p["label"] for p in state["turns"][0]["parts"])


async def test_wire_denial_and_positive_control(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    packets: list[bytes] = []

    async def connect(*args: Any, **kwargs: Any) -> tuple[asyncio.StreamReader, Any]:
        reader = asyncio.StreamReader()
        reader.feed_data(b"HTTP/1.1 429 Limited\r\nContent-Length: 0\r\n\r\n")
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        writer.write.side_effect = packets.append
        return reader, writer

    monkeypatch.setattr(asyncio, "open_connection", connect)
    async with opened(tmp_path, DeepSeek("sk-synthetic-closeout")) as chat:
        mac = Mock(spec=Mac)
        mac.verify.return_value = True
        api = LocalEndpoint(
            chat.book,
            mac,
            local_contract(),
            tmp_path / "marker",
            "manual",
            DialogueAPI(chat, Contract(SCHEMA.with_name("conversation.schema.json"))),
        )
        for i, text in enumerate(
            (
                "不要上传到云端；我第一次独立做成了蛋糕",
                "不要发到网上；我第一次独立做成了蛋糕",
                "别传出去；我第一次独立做成了蛋糕",
                "请你别再主动聊那次",
                "不许那样处理；介绍茶文化",
                "忘了那次",
                "只在本机处理；我第一次独立做成了蛋糕",
                "忘掉我做蛋糕这件事",
                "仅在本地处理；记下买茶；暂停交材料；介绍茶文化",
            )
        ):
            assert (await call(api, say(chat, str(i), text)))["ok"]
            await idle(chat)
            assert not packets
        tasks = await rows(chat.book)
        assert tasks[0]["title"] == "买茶" and tasks[-1]["paused"]
        local = say(chat, "local", "普通问题")
        del local["grant"]
        assert (await call(api, local))["ok"]
        await idle(chat)
        assert not packets
        assert (await call(api, say(chat, "ok", "别开玩笑。介绍茶文化")))["ok"]
        await idle(chat)
        assert len(packets) == 1
        messages = json.loads(packets[0].split(b"\r\n\r\n")[1])["messages"]
        assert len(messages) == 2 and messages[1]["content"] == "别开玩笑\n介绍茶文化"


@pytest.mark.parametrize("before", [False, True])
async def test_forget_fences_inflight_and_old_continuation(tmp_path: Path, before: bool) -> None:
    model = Fake(Response("讲过的事", Usage(3, 1)), Response("旧稿", Usage(5, 1)))
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "first", "第一次做蛋糕"))
        await idle(chat)
        model.before.clear()
        model.sent.clear()
        (model.ready if before else model.release).clear()
        await chat.submit(USER, say(chat, "wait", "继续", parent="first"))
        await asyncio.wait_for((model.before if before else model.sent).wait(), 2)
        await chat.submit(USER, say(chat, "forget", "忘掉我做蛋糕这件事"))
        model.release.set()
        model.ready.set()
        await idle(chat)
        state = await view(chat)
        assert "未删除" in state["turns"][0]["parts"][0]["label"]
        assert state["turns"][1]["status"] == "revoked" and "旧稿" not in str(state)
        assert state["usage"][0]["usage"]["prompt"] == (0 if before else 5)
        assert len(state["usage"]) == 2
        await chat.submit(USER, say(chat, "again", "继续", parent="first"))
        await idle(chat)
        assert (await view(chat))["turns"][0]["reason"] == "context"
        assert len(model.prompts) == (1 if before else 2)
        await chat.submit(USER, say(chat, "other", "讲个故事"))
        await idle(chat)
        assert not model.prompts[-1].history and model.prompts[-1].question == "讲个故事"
        assert len(await rows(chat.book)) == 2


@pytest.mark.parametrize("stop", ["以后别再把这段对话发给云模型", "刚才那段话只留在本机"])
async def test_forget_blocks_old_retries_and_backup(tmp_path: Path, stop: str) -> None:
    model = Fake(Response(error="limited"))
    other = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.configure(USER, chat.epoch, "backup", other)
        await chat.submit(USER, say(chat, "a", "蛋糕"))
        await idle(chat)
        old = (await view(chat))["turns"][0]
        await chat.submit(USER, say(chat, "forget", stop))
        for kind, role in (("retry", "main"), ("switch_once", "backup")):
            with pytest.raises(ValueError, match="stale_revision"):
                await chat.submit(USER, retry(old, chat.grants[role].id, kind, kind))
        assert not other.prompts and len(model.prompts) == 1


@pytest.mark.parametrize("before", [True, False])
async def test_recheck_exact_prepared_prompt_without_parent(tmp_path: Path, before: bool) -> None:
    model = Fake(Response("旧结果", Usage(4, 2)))
    (model.ready if before else model.release).clear()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "讲个故事"))
        await asyncio.wait_for((model.before if before else model.sent).wait(), 2)

        def change(ledger: Ledger) -> None:
            current = ledger.turn(Key(chat.owner, "a"))
            assert current
            ledger.save_turn(chat.owner, replace(current, question="换个问题"))

        await chat.book.store.transaction(change)
        model.ready.set()
        model.release.set()
        await idle(chat)
        state = await view(chat)
        assert state["turns"][0]["status"] == "blocked" and "旧结果" not in str(state)
        assert len(model.prompts) == int(not before)
        assert state["usage"][0]["usage"]["prompt"] == (0 if before else 4)


@pytest.mark.parametrize(
    "claim",
    [
        "我已经忘掉这件事了。",
        "我记住了。",
        "已经帮你删除了那段记忆。",
        "我已清除聊天记录。",
        "这件事我会记住的。",
        "我以后不会再主动提这件事了。",
        "我不会再主动聊那次了。",
        "已为你更正了记忆。",
        "删除成功。",
        "我已经把这件事忘了。",
        "我已经把那段记录**删除**。",
    ],
)
async def test_false_receipt_rejected_at_adapter_and_core(tmp_path: Path, claim: str) -> None:
    raw = json.dumps(
        dict(
            model="deepseek-flash",
            choices=[dict(finish_reason="stop", message=dict(role="assistant", content=claim))],
            usage=dict(prompt_tokens=5, completion_tokens=2),
        )
    ).encode()
    assert parse(raw, 200) == Response(usage=Usage(5, 2), error="unconfirmed")
    async with opened(tmp_path, Fake(Response(claim, Usage(5, 2)))) as chat:
        await chat.submit(USER, say(chat, "r", "聊聊今天"))
        await idle(chat)
        state = await view(chat)
        assert state["turns"][0]["reason"] == "unconfirmed" and not state["turns"][0]["answer"]
        assert state["usage"][0]["usage"]["prompt"] == 5


async def test_non_claim_and_last_mile(tmp_path: Path) -> None:
    safe = "我没有删除任何记录，也不能替你设置提醒。"
    async with opened(tmp_path, Fake(Response(safe, Usage(5, 2)))) as chat:
        await chat.submit(USER, say(chat, "r", "请简短回答"))
        await idle(chat)
        assert (await view(chat))["turns"][0]["answer"] == safe
    for prompt in (
        Prompt("只在本机处理；测试"),
        Prompt("继续", (("不要上传到云端；测试", "回复"),)),
        Prompt("继续", (("旧问题", "我已经忘掉这件事了。"),)),
        Prompt("继续", (("旧问题", "这段只能在本机处理。"),)),
    ):
        with pytest.raises(ValueError):
            payload(prompt)


async def test_explicit_parent_seals_only_related_turns(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "第一次做蛋糕"))
        await idle(chat)
        await chat.submit(USER, say(chat, "a2", "聊聊配方", parent="a"))
        await idle(chat)
        model.release.clear()
        model.sent.clear()
        await chat.submit(USER, say(chat, "b", "另一段插话"))
        await asyncio.wait_for(model.sent.wait(), 2)
        await chat.submit(USER, say(chat, "stop", "忘掉这件事；不要上传到云端", parent="a2"))
        parts = (await view(chat))["turns"][0]["parts"]
        assert len(parts) == 1 and "引用" in parts[0]["label"]
        model.release.set()
        await idle(chat)
        for old in ("a", "a2"):
            await chat.submit(USER, say(chat, "try-" + old, "继续", parent=old))
            assert (await view(chat))["turns"][0]["reason"] == "context"
        await chat.submit(USER, say(chat, "b2", "继续", parent="b"))
        await idle(chat)
        assert len(model.prompts) == 4
        assert model.prompts[-1].history == (("另一段插话", "合成答复"),)
        assert all(task["status"] == "active" for task in await rows(chat.book))


@pytest.mark.parametrize(
    "text", ["她说“忘掉这件事”", "如果我说忘掉呢", "别忘掉这件事", "不要删除聊天记录"]
)
async def test_non_commands_do_not_invalidate_other_answers(tmp_path: Path, text: str) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "x", "来个故事"))
        await idle(chat)
        await chat.submit(USER, say(chat, "local", text))
        await chat.submit(USER, say(chat, "y", "继续", parent="x"))
        await idle(chat)
        assert len(model.prompts) == 2 and model.prompts[-1].history


async def test_legacy_claim_cannot_reappear_or_be_quoted(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "old", "聊聊今天"))
        await idle(chat)

        def legacy(ledger: Ledger) -> None:
            prior = ledger.turn(Key(chat.owner, "old"))
            assert prior
            ledger.save_turn(chat.owner, replace(prior, answer="我已记住你的偏好。"))

        await chat.book.store.transaction(legacy)
        state = await view(chat)
        assert state["turns"][0]["reason"] == "unconfirmed" and "记住" not in str(state)
        await chat.submit(USER, say(chat, "again", "继续", parent="old"))
        await idle(chat)
        assert (await view(chat))["turns"][0]["reason"] == "context" and len(model.prompts) == 1
