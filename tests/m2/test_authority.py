import asyncio
import json
from pathlib import Path
from typing import Any, cast
from unittest.mock import Mock

import pytest

from hestia_core.adapters.contracts import Contract
from hestia_core.adapters.deepseek import DeepSeek, parse
from hestia_core.adapters.dialogue import DialogueAPI
from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.bootstrap import SCHEMA, local_contract
from hestia_core.domain.control import Message
from hestia_core.domain.conversation import Prompt, Response, Usage
from tests.m1.test_book import rows
from tests.m1.test_endpoint import call
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.fixtures import FakeClock
from tests.support.promises import USER, T, alarm

pytestmark = pytest.mark.asyncio


def retry(row: dict[str, Any], grant: str, request: str = "retry", kind: str = "retry") -> Message:
    return dict(
        protocol_version=1,
        request_id=request,
        kind=kind,
        grant=grant,
        claim=row["claim"],
        target=row["request_id"],
        occurred_at=T,
    )


async def test_failure_choice_and_no_sticky_route(tmp_path: Path) -> None:
    main = Fake(Response(error="limited"))
    backup = Fake()
    async with opened(tmp_path, main) as chat:
        await chat.configure(USER, chat.epoch, "backup", backup)
        speech = say(chat, "one", "帮我记下买茶；谈谈茶文化")
        await chat.submit(USER, speech)
        await idle(chat)
        original = (await view(chat))["turns"][0]
        assert original["reason"] == "limited" and not backup.prompts
        grant = chat.grants["backup"].id
        command = retry(original, grant, kind="switch_once")
        with pytest.raises(ValueError):
            await chat.submit(USER, command | {"grant": "0" * 32})
        assert not backup.prompts
        first, second = await asyncio.gather(chat.submit(USER, command), chat.submit(USER, command))
        assert first == second
        await idle(chat)
        assert len(backup.prompts) == 1 and backup.prompts[0].question == "谈谈茶文化"
        assert not backup.prompts[0].history and len(await rows(chat.book)) == 3
        with pytest.raises(ValueError, match="stale_revision"):
            await chat.submit(USER, retry(original, grant, "extra", "switch_once"))
        await chat.submit(USER, say(chat, "two", "谈谈绿茶", parent="one"))
        assert (await view(chat))["turns"][0]["reason"] == "context"
        await chat.submit(USER, say(chat, "three", "换个话题"))
        await idle(chat)
        assert len(main.prompts) == 2 and not main.prompts[-1].history
        assert [a["route"] for a in (await view(chat))["usage"]] == ["main", "backup", "main"]


@pytest.mark.parametrize("before", [True, False])
async def test_revoke_during_transport(before: bool, tmp_path: Path) -> None:
    model = Fake(Response("旧内容", Usage(20, 4)))
    (model.ready if before else model.release).clear()
    async with opened(tmp_path, model) as chat:
        epoch = chat.epoch
        await chat.submit(USER, say(chat, "r", "讲个故事"))
        await asyncio.wait_for((model.before if before else model.sent).wait(), 2)
        await chat.configure(USER, epoch, "main", None)
        with pytest.raises(ValueError, match="stale_revision"):
            await chat.configure(USER, epoch, "main", model)
        await chat.configure(USER, chat.epoch, "main", Fake())
        model.release.set()
        model.ready.set()
        await idle(chat)
        state = await view(chat)
        assert state["turns"][0]["status"] == "revoked" and "旧内容" not in str(state)
        item = state["usage"][0]
        assert item["sent"] != before and item["usage"]["prompt"] == (0 if before else 20)
        assert len(model.prompts) == int(not before)


async def test_concurrent_question_and_supersession(tmp_path: Path) -> None:
    model = Fake(
        Response("旧答", Usage(1, 1)), Response("插话", Usage(2, 2)), Response("新答", Usage(3, 3))
    )
    model.release.clear()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "讲个故事"))
        await asyncio.wait_for(model.sent.wait(), 2)
        old = (await view(chat))["turns"][0]
        model.sent.clear()
        await chat.submit(USER, say(chat, "b", "换个话题"))
        await asyncio.wait_for(model.sent.wait(), 2)
        assert [t["status"] for t in (await view(chat))["turns"]] == ["pending", "pending"]
        await chat.submit(USER, say(chat, "c", "只要标题", replace="a", claim=old["claim"]))
        await chat.submit(USER, say(chat, "ctrl", "暂停交材料"))
        assert (await rows(chat.book))[-1]["paused"]
        await chat.book.handle(USER, alarm())
        await chat.book.tick()
        assert len((await rows(chat.book))[0]["notices"]) == 1
        model.release.set()
        await idle(chat)
        state = await view(chat)
        assert [t["answer"] for t in state["turns"]] == ["", "新答", "插话", ""]
        assert [a["usage"]["prompt"] for a in state["usage"]] == [3, 2, 1]


async def test_retry_cap_timeout_and_correction(tmp_path: Path) -> None:
    model = Fake(
        Response("late", Usage(11, 1)), Response(error="limited"), Response(error="limited")
    )
    model.release.clear()
    async with opened(tmp_path, model, timeout=0.1) as chat:
        await chat.submit(USER, say(chat, "a", "讲个故事"))
        await asyncio.wait_for(model.sent.wait(), 2)
        async with asyncio.timeout(3):
            while (await view(chat))["turns"][0]["status"] != "failed":
                await asyncio.sleep(0.01)
        row = (await view(chat))["turns"][0]
        assert row["reason"] == "timeout"
        await chat.submit(USER, retry(row, chat.grants["main"].id))
        await chat.configure(USER, chat.epoch, "main", None)
        model.release.set()
        await idle(chat)
        attempt = row["claim"]
        state = await view(chat)
        assert len(state["usage"]) == 2 and "late" not in state["turns"][0]["answer"]
        assert state["usage"][-1]["usage"]["prompt"] == 11
        for version in (2, 3, 3, 2):
            await chat.correct(attempt, version, Usage(22, version), version, "TEST")
        assert (await view(chat))["usage"][-1]["micros"] == 3
        with pytest.raises(ValueError, match="receipt_conflict"):
            await chat.correct(attempt, 3, Usage(10, 3), 4, "TEST")
        with pytest.raises(ValueError):
            await chat.correct("unknown", 2, Usage(0, 0), 0, "TEST")
    async with opened(tmp_path / "budget", Fake(*[Response(error="network")] * 3)) as chat:
        cmd = say(chat, "r", "讲个故事")
        for i in range(3):
            await chat.submit(USER, cmd)
            await idle(chat)
            cmd = retry((await view(chat))["turns"][0], chat.grants["main"].id, f"manual{i}")
        with pytest.raises(ValueError, match="attempt_limit"):
            await chat.submit(USER, cmd)
        state = await view(chat)
        assert len(state["usage"]) == 3 and all(a["held"] > 0 for a in state["usage"])


async def test_context_refuses_loss_of_constraints_and_prunes(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "a", "不许开玩笑。认真介绍一下茶"))
        await idle(chat)
        for i in range(1, 6):
            await chat.submit(USER, say(chat, str(i), "继续", parent="a" if i == 1 else str(i - 1)))
            await idle(chat)
        assert "不许开玩笑" in model.prompts[-1].history[0][0]
        assert (await view(chat))["turns"][0]["reason"] == "context"
        cast(FakeClock, chat.book.clock).advance_wall(86401)
        assert not (await view(chat))["turns"]
        assert len((await view(chat))["usage"]) == 5


async def test_ipc_grants_and_egress(tmp_path: Path) -> None:
    async with opened(tmp_path) as chat:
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
        command = say(chat, "r", "讲个笑话")
        for bad in [
            command | {"draft": True},
            command | {"offset": 0},
            command | {"target": "A"},
            command | {"parent": "p", "target": "A", "revision": 1},
            command | {"zone": "Bad/Zone"},
            command | {"request_id": "r", "role": "ignore"},
            command | {"claim": "abc"},
        ]:
            assert not (await call(api, bad))["ok"]
        assert (await call(api, command))["ok"]
        assert not chat.jobs and (await view(chat))["turns"][0]["reason"] == "disabled"
        binding: Message = dict(
            kind="bind_model",
            epoch=chat.epoch,
            role="main",
            model="deepseek-flash",
            purpose="submitted_chat",
            token="sk-SYNTHETIC-SECRET",
        )
        for override in [
            {"url": "https://example.org"},
            {"model": "another"},
            {"purpose": "anything"},
            {"purpose": "memory_extract"},
            {"purpose": "memory_reference"},
        ]:
            assert not (await call(api, binding | override))["ok"]
        assert (await call(api, binding))["ok"]
        assert not (await call(api, binding))["ok"]
        assert not (await call(api, dict(kind="revoke_model", epoch=binding["epoch"])))["ok"]
        assert (await call(api, dict(kind="revoke_model", epoch=chat.epoch)))["ok"]
        snap = await call(api, dict(kind="dialogue", offset=0))
        assert not snap["grants"] and "SYNTHETIC" not in str(snap)
        assert not (await call(api, dict(kind="correct", micros=3)))["ok"]
    assert b"SYNTHETIC" not in (tmp_path / "core.sqlite3").read_bytes()


async def test_http_wire_and_response(monkeypatch: pytest.MonkeyPatch) -> None:
    packets: list[bytes] = []

    async def connect(*args: Any, **kwargs: Any) -> tuple[asyncio.StreamReader, Any]:
        assert args == ("api.deepseek.com", 443) and kwargs["server_hostname"] == args[0]
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"HTTP/1.1 302 Found\r\nLocation: https://other.invalid\r\nContent-Length: 0\r\n\r\n"
        )
        reader.feed_eof()
        writer = Mock(spec=asyncio.StreamWriter)
        writer.write.side_effect = packets.append
        return reader, writer

    async def gate(send: Any) -> bool:
        send()
        return True

    monkeypatch.setattr(asyncio, "open_connection", connect)
    result = await DeepSeek("sk-SYNTHETIC-SECRET").complete(Prompt("你好"), gate)
    assert result.error == "provider" and len(packets) == 1
    header, body = packets[0].split(b"\r\n\r\n")
    assert header.startswith(b"POST /chat/completions HTTP/1.1") and b"SYNTHETIC" not in body
    assert set(json.loads(body)) == {
        "messages",
        "temperature",
        "max_tokens",
        "stream",
        "model",
        "thinking",
    }
    for raw in [b"{}", b"not-json", b'{"model":1,"model":2}']:
        assert not parse(raw, 200).answer
    choice = {"finish_reason": "stop", "message": {"role": "assistant", "content": "已设置提醒"}}
    response = json.dumps(
        dict(
            model="deepseek-flash",
            choices=[choice],
            usage=dict(prompt_tokens=10, completion_tokens=1),
        )
    ).encode()
    assert parse(response, 200) == Response(usage=Usage(10, 1), error="unconfirmed")


@pytest.mark.parametrize(
    "answer",
    [
        "明天下午四点提醒我去取件",
        "取消交报告",
        "明天下午五点提醒我去取件",
        "明天下午四点提醒我缴费",
        "明天下午四点提醒我去取件；取消交材料",
    ],
)
async def test_suggestion_never_commits(answer: str, tmp_path: Path) -> None:
    model = Fake(Response(answer, Usage(1000, 200, 400, 80)))
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "r", "明天下午四点叫我去取件"))
        await idle(chat)
        state = await view(chat)
        valid = answer == "明天下午四点提醒我去取件"
        assert state["turns"][0]["answer"] == (answer if valid else "")
        assert [t["revision"] for t in await rows(chat.book)] == [1, 1]
        assert state["usage"][0]["reference_nanos"] == (211200, 422400)
        if valid:
            await chat.submit(USER, say(chat, "confirmed", answer))
            assert (await rows(chat.book))[0]["title"] == "去取件"
            assert len(model.prompts) == 1


async def test_protected_siblings_and_incomplete_alarm(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        for i, text in enumerate(
            [
                "明天下午三点提醒我",
                "明天下午三点提醒我一下",
                "别发给模型；讲一个故事",
                "仅本机，介绍南京",
                "明天早上十二点提醒我吃药",
            ]
        ):
            await chat.submit(USER, say(chat, str(i), text))
            assert not chat.jobs
        assert len(await rows(chat.book)) == 2
        with pytest.raises(ValueError, match="credential_in_speech"):
            await chat.submit(USER, say(chat, "oops", "sk-SYNTHETIC-SECRET"))
        assert len((await view(chat))["turns"]) == 5


async def test_context_expires_during_connect(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        await chat.submit(USER, say(chat, "r", "别开玩笑。认真讲个故事"))
        await idle(chat)
        assert "别开玩笑" in model.prompts[0].question
        clock = cast(FakeClock, chat.book.clock)
        clock.advance_wall(86399)
        model.before.clear()
        model.ready.clear()
        await chat.submit(USER, say(chat, "more", "继续", parent="r"))
        await asyncio.wait_for(model.before.wait(), 2)
        clock.advance_wall(1)
        model.ready.set()
        await idle(chat)
        snapshot = await view(chat)
        assert len(model.prompts) == 1 and snapshot["turns"][0]["reason"] == "context"
        assert not snapshot["usage"][0]["sent"]


async def test_duplicate_binding_and_stale_claim(tmp_path: Path) -> None:
    async with opened(tmp_path, DeepSeek("sk-synthetic-key-only")) as chat:
        with pytest.raises(ValueError, match="duplicate_binding"):
            await chat.configure(USER, chat.epoch, "backup", DeepSeek("sk-synthetic-key-only"))
        assert "backup" not in chat.grants
        await chat.submit(USER, say(chat, "first", "记下测试"))
        with pytest.raises(ValueError, match="stale_revision"):
            await chat.submit(USER, say(chat, "again", "取消交报告", replace="first", claim=""))
        assert len(await rows(chat.book)) == 3
