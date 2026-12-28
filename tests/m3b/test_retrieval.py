"""M3B: exact local IPC path, evidence filtering and saved paraphrase replay."""

from dataclasses import replace
from pathlib import Path
from typing import cast
from unittest.mock import Mock

import pytest

from hestia_core.adapters.contracts import Contract
from hestia_core.adapters.dialogue import DialogueAPI
from hestia_core.adapters.ipc.local import LocalEndpoint
from hestia_core.adapters.mac import Mac
from hestia_core.application.conversation import Conversation
from hestia_core.application.ports import Ledger
from hestia_core.bootstrap import SCHEMA, local_contract
from hestia_core.domain.control import Message
from hestia_core.domain.memory import Memory
from hestia_core.domain.memory_recall import recall
from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import manage, page
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import T


def memory_answer(response: Message) -> dict[str, object]:
    result = response.get("memory_answer")
    assert isinstance(result, dict)
    return cast(dict[str, object], result)


def answer_references(answer: dict[str, object]) -> list[dict[str, object]]:
    result = answer.get("references")
    assert isinstance(result, list)
    return cast(list[dict[str, object]], result)


def answer_text(answer: dict[str, object]) -> str:
    result = answer.get("text")
    assert isinstance(result, str)
    return result


def endpoint(chat: Conversation, path: Path) -> LocalEndpoint:
    mac = Mock(spec=Mac)
    mac.verify.return_value = True
    return LocalEndpoint(
        chat.book,
        mac,
        local_contract(),
        path / "stop",
        "manual",
        DialogueAPI(chat, Contract(SCHEMA.with_name("conversation.schema.json"))),
    )


def memory(memory_id: str, fact: str, *, revision: int = 1, recall_blocked: bool = False) -> Memory:
    return Memory(
        memory_id=memory_id,
        revision=revision,
        fact=fact,
        source_id="synthetic-source",
        source_at=T,
        zone="Asia/Shanghai",
        recorded_at=T,
        fact_source="synthetic-source",
        fact_at=T,
        fact_zone="Asia/Shanghai",
        changed_at=T,
        proactive_blocked=False,
        cloud_blocked=False,
        recall_blocked=recall_blocked,
    )


async def put(chat: Conversation, *items: Memory) -> None:
    def insert(ledger: Ledger) -> None:
        for item in items:
            ledger.put_memory(chat.owner, item)

    await chat.book.store.transaction(insert)


@pytest.mark.asyncio
async def test_memory_question_is_local_transient_and_idempotently_recomputed(
    tmp_path: Path,
) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save-cake", "记住我第一次独立做成了蛋糕"))
        query = say(chat, "recall-cake", "我那天说第一次独立做成了什么？")

        first = await call(api, query, lose=True)
        second = await call(api, query)
        answer = memory_answer(second)
        assert first == {}
        assert answer["status"] == "supported"
        assert "第一次独立做成了蛋糕" in answer_text(answer)
        assert answer_references(answer)[0]["revision"] == 1
        receipt = cast(dict[str, object], second["receipt"])
        assert receipt == {"request_id": "recall-cake", "kind": "turn_receipt"}
        await idle(chat)
        assert model.prompts == []
        state = await view(chat)
        assert state["usage"] == []
        assert all(turn["request_id"] != "recall-cake" for turn in state["turns"])
        (saved,) = await page(api)
        assert saved["fact"] == "我第一次独立做成了蛋糕"


@pytest.mark.asyncio
async def test_recall_block_and_deletion_are_checked_against_current_rows(tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save", "记住我第一次独立做成了蛋糕"))
        (item,) = await page(api)

        # Proactive suppression is not a direct-recall prohibition.
        await call(api, manage(item, "disable", "no-proactive", purpose="proactive"))
        answer = await call(api, say(chat, "q1", "我那天说第一次独立做成了什么？"))
        assert memory_answer(answer)["status"] == "supported"

        current = (await page(api))[0]
        await call(api, manage(current, "disable", "no-recall", purpose="recall"))
        blocked = await call(api, say(chat, "q2", "我那天说第一次独立做成了什么？"))
        blocked_answer = memory_answer(blocked)
        assert blocked_answer["status"] == "none"
        assert blocked_answer["references"] == []
        assert "蛋糕" not in answer_text(blocked_answer)

        current = (await page(api))[0]
        review = await call(api, manage(current, "review"))
        await call(api, manage(current, "delete", "delete", claim=str(review["claim"])))
        deleted = await call(api, say(chat, "q3", "我那天说第一次独立做成了什么？"))
        assert memory_answer(deleted)["status"] == "none"
        assert memory_answer(deleted)["references"] == []


@pytest.mark.asyncio
async def test_correction_changes_only_current_retrieval_after_restart(tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save", "记住我第一次独立做成了蛋糕"))
        (old,) = await page(api)
        await call(api, manage(old, "correct", "fix", text="我第一次独立做成了饼干"))

    async with opened(tmp_path, Fake(), seed=False) as chat:
        api = endpoint(chat, tmp_path)
        answer = await call(api, say(chat, "q", "我那天说第一次独立做成了什么？"))
        result = memory_answer(answer)
        assert "饼干" in answer_text(result)
        assert "蛋糕" not in answer_text(result)
        assert answer_references(result)[0]["revision"] == 2


@pytest.mark.asyncio
async def test_same_name_relation_stays_ambiguous(tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        api = endpoint(chat, tmp_path)
        await put(
            chat, memory("a" * 32, "同学小林参与课程项目"), memory("b" * 32, "同事小林参与工作项目")
        )
        response = await call(api, say(chat, "same-name", "小林参加的是什么项目？"))
        answer = memory_answer(response)
        assert answer["status"] == "ambiguous"
        assert answer["references"] == []


def test_evidence_limits_partial_answers_and_wrong_neighbours() -> None:
    cake = memory("1" * 32, "我第一次独立做成了蛋糕")
    taste = recall("我第一次做成的蛋糕是什么口味？", [cake])
    assert taste and taste.status == "partial" and "没有记下口味" in taste.text

    quote = recall("把我那天的原话逐字念出来", [cake])
    assert quote and quote.status == "none" and "没有保存" in quote.text

    dessert = recall("我第一次做成的蛋糕是我第一次做成的甜点吗？", [cake])
    assert dessert and dessert.status == "partial" and "不能证明" in dessert.text

    attempt = recall("我第一次就把蛋糕做成功了吗？", [cake])
    assert attempt and attempt.status == "partial" and "第一次尝试" in attempt.text

    no_guess = recall("我第一次做成的面包是什么？", [cake])
    assert no_guess and no_guess.status == "none" and not no_guess.references

    preference = recall("我一直都爱吃甜食吧？", [cake])
    assert preference and preference.status == "none" and not preference.references

    unrelated = recall("早安，哈哈", [cake])
    assert unrelated is None

    # A separate request for analysis must not make an earlier time reference
    # look like a question about saved memory.
    ordinary_analysis = recall("我忘了那次的比分，你能帮我分析吗？", [cake])
    assert ordinary_analysis is None

    ordinary_statement = recall("我告诉你，今天风很大。", [cake])
    assert ordinary_statement is None
    remembered_statement = recall("我以前说过我不爱香菜。", [cake])
    assert remembered_statement is None


ORIGINAL = (
    ("我那天说第一次独立做成了什么？", "我第一次独立做成了蛋糕"),
    ("我以前说喜欢哪种茶？", "我喜欢清淡的绿茶"),
    ("我上次在什么地方跑步？", "我上周在北山公园跑步"),
    ("之前我说离散数学考试改到几点了吗？", "我离散数学考试改到周三上午九点"),
    ("我以前提到同事小林参加什么项目？", "我同事小林参加课程项目"),
    ("我之前完成了哪项核对？", "我第一次独立完成了订单核对"),
    ("我告诉你我收藏什么唱片？", "我收藏黑胶唱片"),
    ("我之前告诉你我家猫叫什么？", "我家猫叫点点"),
    ("之前我说要给妈妈买什么？", "我准备给妈妈买一盆绿萝"),
    ("我以前说过不喜欢哪种调料？", "我不喜欢香菜"),
)


def test_ten_paraphrases_are_supported_by_their_current_fixture() -> None:
    pool = [memory(f"{n + 1:032x}", fact) for n, (_, fact) in enumerate(ORIGINAL)]
    for (query, _), expected in zip(ORIGINAL, pool, strict=True):
        for candidates in ([expected], pool):
            result = recall(query, candidates)
            assert result and result.status in ("supported", "partial")
            assert [r.memory_id for r in result.references] == [expected.memory_id]


@pytest.mark.asyncio
async def test_original_explicit_path_reopens_with_only_self_facts(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        for n, (_, fact) in enumerate(ORIGINAL):
            await call(api, say(chat, f"source-{n}", "记住：" + fact))
        items = await page(api)
        assert {item["source_id"] for item in items} == {f"source-{n}" for n in range(10) if n != 4}
        assert all("小林" not in item["fact"] for item in items)
    model = Fake()
    async with opened(tmp_path, model, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        by_source = {item["source_id"]: item for item in await page(api)}
        for n, (query, fact) in enumerate(ORIGINAL):
            answer = memory_answer(await call(api, say(chat, f"ask-{n}", query)))
            if n == 4:
                # The original candidate describes a colleague, not the user.
                assert answer["status"] == "none" and not answer_references(answer)
                continue
            assert answer["status"] == "supported" and fact in answer_text(answer)
            assert answer_references(answer) == [
                {"memory_id": by_source[f"source-{n}"]["memory_id"], "revision": 1}
            ]
        assert not model.prompts and not (await view(chat))["usage"]


def test_off_on_gain_and_kept_hard_paraphrase_regression() -> None:
    query = "我那天说第一次独立做成了什么？"
    note = memory("d" * 32, "我第一次独立做成了蛋糕")
    off = recall(query, [])
    on = recall(query, [note])
    assert off and off.status == "none" and not off.references
    assert on and on.status == "supported" and on.references[0].memory_id == note.memory_id

    # This initially failed the character-pair baseline; keep it as a fixed regression.
    paraphrase = recall("我上次说烘焙成功的是哪一样？", [note])
    assert paraphrase and paraphrase.status == "supported"


@pytest.mark.asyncio
async def test_direct_command_scope_prevents_parent_or_mixed_cloud_path(tmp_path: Path) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save", "记住我第一次独立做成了蛋糕"))
        linked = say(chat, "linked", "我那天说第一次独立做成了什么？", parent="missing")
        response = await call(api, linked)
        assert "memory_answer" not in response
        assert cast(dict[str, object], response["receipt"])["kind"] == "turn_receipt"

        # A mixed action is not stolen by the recall path.
        mixed = say(chat, "mixed", "我那天说第一次独立做成了什么？顺便提醒我明天交材料")
        result = await call(api, mixed)
        assert "memory_answer" not in result
        await idle(chat)
        assert all("蛋糕" not in str(prompt.messages()) for prompt in model.prompts)


@pytest.mark.asyncio
async def test_memory_answer_is_not_recovered_from_dialogue_after_restart(tmp_path: Path) -> None:
    async with opened(tmp_path, Fake()) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save", "记住我第一次独立做成了蛋糕"))
        answer = await call(api, say(chat, "q", "我那天说第一次独立做成了什么？"))
        assert memory_answer(answer)["status"] == "supported"

    async with opened(tmp_path, Fake(), seed=False) as chat:
        state = await view(chat)
        assert all(turn["request_id"] != "q" for turn in state["turns"])
        assert "我第一次独立做成了蛋糕" not in str(state)
        api = endpoint(chat, tmp_path)
        new_answer = await call(api, say(chat, "q2", "我那天说第一次独立做成了什么？"))
        assert memory_answer(new_answer)["status"] == "supported"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fragment,code",
    [
        ("sk-fakeexample1234", "credential_in_speech"),
        ("ＳＫ－synthetic98765", "credential_in_speech"),
        ("\u0001", "invalid_command"),
        ("\t", "invalid_command"),
    ],
)
async def test_invalid_recall_is_rejected_before_receipt_or_retrieval(
    tmp_path: Path, fragment: str, code: str
) -> None:
    model = Fake()
    async with opened(tmp_path, model) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "save", "记住我喜欢清淡的绿茶"))
        query = say(chat, "q", "我以前说喜欢哪种茶？" + fragment)
        assert await call(api, query) == {"ok": False, "code": code}
        assert await call(api, query) == {"ok": False, "code": code}
        clean = memory_answer(await call(api, say(chat, "q", "我以前说喜欢哪种茶？")))
        assert clean["status"] == "supported"
        assert not model.prompts and not (await view(chat))["usage"]
        assert all(t["request_id"] != "q" for t in (await view(chat))["turns"])


@pytest.mark.parametrize(
    "query,wrong",
    [
        ("我说过不喜欢什么？", "我喜欢橙子"),
        ("我说过喜欢什么？", "我不喜欢橙子"),
        ("我家狗以前叫什么？", "我家猫叫小雨"),
        ("我之前说同事小林参加哪个项目？", "我参加了合唱项目"),
        ("小林参加的是什么项目？", "我参加了机器人项目"),
        ("我哪次说过物理考试改到几点？", "我数学考试改到周五九点"),
        ("我之前说过物理考试改到几点？", "我数学考试改到周五九点"),
        ("我第一次做成的面包叫什么？", "我第一次做成了陶杯"),
    ],
)
def test_distinct_subjects_and_polarity_are_not_supported_by_overlap(
    query: str, wrong: str
) -> None:
    result = recall(query, [memory("1" * 32, wrong)])
    assert result is not None and result.status == "none" and result.references == ()


@pytest.mark.asyncio
async def test_correction_cannot_clone_a_blocked_memory(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        await call(api, say(chat, "a", "记住：我第一次独立做成了豆腐"))
        await call(api, say(chat, "b", "我第一次独立做成了果酱"))
        other, target = await page(api)
        await call(api, manage(target, "disable", "stop", purpose="recall"))
        refused = await call(api, manage(other, "correct", "change", text="第一次独立做成豆腐"))
        assert refused == {"ok": False, "code": "duplicate_memory"}
        assert (await page(api))[0] == other


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked_first", [False, True])
async def test_legacy_twins_do_not_bypass_a_ban_or_mutate_by_row_order(
    tmp_path: Path, blocked_first: bool
) -> None:
    explicit = memory("1" * 32, "我第一次独立做成了陶杯", recall_blocked=True)
    automatic = replace(
        memory("2" * 32, "第一次独立做成陶杯"),
        reason="experience",
        source_id="auto",
        fact_source="auto",
        fact_at=T - 86400,
    )
    async with opened(tmp_path, seed=False) as chat:
        await put(chat, *((explicit, automatic) if blocked_first else (automatic, explicit)))
        original = await page(endpoint(chat, tmp_path))
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        for i, query in enumerate(
            ("我之前说第一次独立做成了什么？", "我昨天说第一次独立做成了什么？")
        ):
            answer = memory_answer(await call(api, say(chat, f"q{i}", query)))
            assert answer["status"] == "none" and not answer_references(answer)
        await call(api, say(chat, "auto-again", "我第一次独立做成了陶杯"))
        refused = await call(api, say(chat, "reconfirm", "记住：我第一次独立做成了陶杯"))
        assert refused == {"ok": False, "code": "duplicate_memory"}
        assert await page(api) == original
