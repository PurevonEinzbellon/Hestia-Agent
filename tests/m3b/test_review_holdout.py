"""E-01: first run after rule freeze, then retained as regression, never product acceptance."""

from pathlib import Path

import pytest

from tests.m1.test_endpoint import call
from tests.m3a.test_explicit import endpoint, manage, page
from tests.m3b.test_retrieval import answer_references, answer_text, memory_answer
from tests.support.b2 import Fake, idle, opened, say, view
from tests.support.promises import T

pytestmark = pytest.mark.asyncio

# Independent of the original ten facts and of the compact-summary smoke tests.
# Last field must not be in the question. Source IDs, not keywords, decide attribution.
FRESH = (
    ("记住：我的专业是建筑学", "以前我告诉过你自己读的是什么专业？", "建筑学"),
    ("我第一次自己把竹篮做成了", "上次我提到首次独立做成的东西是什么？", "竹篮"),
    ("记住我收藏旧车票", "还记得我收藏的是哪类东西吗？", "旧车票"),
    ("记住我不喜欢茴香", "我以前说过哪种食材是我不喜欢的？", "茴香"),
    ("我终于通过了潜水测验", "我之前说终于通过哪项测验了？", "潜水测验"),
    ("记住：我家小狗叫麦芽", "还记得我家狗的名字叫什么吗？", "麦芽"),
    ("记住我的昵称是海棠", "我之前提到的昵称是什么？", "海棠"),
    ("我第一次跑完了环湖越野赛", "我以前说首次跑完的是哪场赛事？", "环湖越野赛"),
    ("记住我准备给爸爸买一架望远镜", "我上次提过打算给爸爸买什么？", "望远镜"),
    ("我第一次拿到了摄影奖学金", "我那天说首次拿到了什么？", "摄影奖学金"),
)
NEGATIVE = (
    "今天的云真漂亮",
    "晚安啦",
    "她说“我第一次通过了物理测验”",
    "转述：我第一次拿到了陶艺奖",
    "假设我收藏了奖章",
    "如果我第一次跑完了山地赛就好了",
    "记住：我朋友阿明参加青岚项目",
    "记住：我同事阿明参加星海项目",
)


async def test_mixed_holdout_real_write_reopen_and_ipc(tmp_path: Path) -> None:
    async with opened(tmp_path / "empty", seed=False) as chat:
        api = endpoint(chat, tmp_path / "empty")
        for i, (_, query, _) in enumerate(FRESH):
            off = memory_answer(await call(api, say(chat, f"off-{i}", query)))
            assert off["status"] == "none" and not answer_references(off)
    base = tmp_path / "mixed"
    async with opened(base, seed=False) as chat:
        api = endpoint(chat, base)
        for i, line in enumerate(NEGATIVE):
            await call(api, say(chat, f"negative-{i}", line))
        assert not await page(api)
        for i, (line, query, expected) in enumerate(FRESH):
            assert expected not in query
            await call(api, say(chat, f"fresh-{i}", line))
        for i, line in enumerate(("记住我参加了南城的白帆项目", "记住我参加了北城的白帆项目")):
            await call(api, say(chat, f"collision-{i}", line))
        for i, line in enumerate(("记住我喜欢薄荷", "记住我家猫叫核桃")):
            await call(api, say(chat, f"withdrawn-{i}", line))
            item = (await page(api))[0]
            assert item["source_id"] == f"withdrawn-{i}"
            review = await call(api, manage(item, "review"))
            assert (await call(api, manage(item, "delete", f"erase-{i}", claim=review["claim"])))[
                "ok"
            ]
        saved = {item["source_id"]: item for item in await page(api)}
        assert set(saved) == {f"fresh-{i}" for i in range(10)} | {"collision-0", "collision-1"}
    model = Fake()
    async with opened(base, model, seed=False) as chat:
        api = endpoint(chat, base)
        assert {item["source_id"]: item for item in await page(api)} == saved
        results: list[str] = []
        for i, (_, query, expected) in enumerate(FRESH):
            answer = memory_answer(await call(api, say(chat, f"query-{i}", query)))
            refs = answer_references(answer)
            right = [{"memory_id": saved[f"fresh-{i}"]["memory_id"], "revision": 1}]
            if refs and (refs != right or expected not in answer_text(answer)):
                results.append(f"wrong-{i}")
            elif refs == right and answer["status"] == "supported":
                results.append("right")
            else:
                results.append(f"missing-{i}")
        print("E-01 fresh", results)
        assert all(not x.startswith("wrong") for x in results)
        assert results.count("right") >= 9
        for i, query in enumerate(
            ("我之前说喜欢什么？", "我上次说家猫叫什么？", "阿明参加的是什么项目？")
        ):
            answer = memory_answer(await call(api, say(chat, f"absent-{i}", query)))
            assert answer["status"] == "none" and answer_references(answer) == []
        ambiguous = memory_answer(
            await call(api, say(chat, "ambiguous", "我上次参加的白帆项目在哪个地方？"))
        )
        assert ambiguous["status"] == "ambiguous" and not answer_references(ambiguous)
        await idle(chat)
        assert not model.prompts and not (await view(chat))["usage"]


async def test_yesterday_means_statement_day_in_question_zone(tmp_path: Path) -> None:
    async with opened(tmp_path, seed=False) as chat:
        api = endpoint(chat, tmp_path)
        # 00:06 UTC, Dec 22, is Dec 21 in Los Angeles; 12h later is Dec 22 in both zones.
        await call(api, say(chat, "origin", "记住我收藏贝壳", zone="Asia/Shanghai"))
        (item,) = await page(api)
        for zone, expected in (("America/Los_Angeles", "supported"), ("Asia/Shanghai", "none")):
            query = say(
                chat,
                "west" if zone.startswith("America") else "east",
                "我昨天说过我收藏什么？",
                zone=zone,
                occurred_at=T + 43200,
            )
            answer = memory_answer(await call(api, query))
            assert answer["status"] == expected
            assert answer_references(answer) == (
                [{"memory_id": item["memory_id"], "revision": 1}] if expected == "supported" else []
            )


# Review B: independent of FRESH, held until after the second rule freeze.
# Pass conditions: all ten saved, >=9 correct IDs and current values, no wrong
# citations, no references in controls, no extra model requests. Oldest page only.
PAGED = (
    ("记住：我的家乡是泉州", "我以前提过我的家乡是哪座城市？", "泉州"),
    ("我终于拿到了帆船驾照", "上次我提到终于拿到了什么证件？", "帆船驾照"),
    ("记住：我的生日是十月二日", "还记得我说的生日是几月几号吗？", "十月二日"),
    ("我第一次独立完成了木刻版画", "我之前自己首次完成的是哪件作品？", "木刻版画"),
    ("记住我家兔子叫冬青", "我以前提到家里的兔子叫什么名字？", "冬青"),
    ("我第一次赢得了辩论赛冠军", "还记得我说首次赢得的荣誉是什么吗？", "辩论赛冠军"),
    ("记住我地理考试定在周二下午三点", "我之前说地理考试在几点？", "周二下午三点"),
    ("我第一次考过了急救证", "我上回告诉你我第一次考过的是什么？", "急救证"),
    ("记住我的目标是环岛骑行", "还记得我上次提过的目标是什么吗？", "环岛骑行"),
    ("记住我计划给家人买一台投影仪", "之前我说计划给家人买的东西是什么？", "投影仪"),
)


async def test_second_freeze_oldest_page_and_replay_after_governance(tmp_path: Path) -> None:
    # First fill the real ledger, then move every positive beyond both the
    # management page (20) and the internal candidate scan page (100).
    empty = tmp_path / "empty"
    async with opened(empty, seed=False) as chat:
        api = endpoint(chat, empty)
        for i, (_, query, expected) in enumerate(PAGED):
            assert expected not in query
            answer = memory_answer(await call(api, say(chat, f"empty-{i}", query)))
            assert answer["status"] == "none" and not answer_references(answer)
    store = tmp_path / "paged"
    async with opened(store, seed=False) as chat:
        api = endpoint(chat, store)
        for i, (line, _, _) in enumerate(PAGED):
            assert (await call(api, say(chat, f"wanted-{i}", line)))["ok"]
        saved = {item["source_id"]: item for item in await page(api)}
        assert set(saved) == {f"wanted-{i}" for i in range(10)}
        assert sum(item["reason"] == "experience" for item in saved.values()) == 4
        for i in range(100):
            line = f"记住我收藏第{i + 1}期航海杂志"
            assert (await call(api, say(chat, f"other-{i}", line)))["ok"]
    model = Fake()
    async with opened(store, model, seed=False) as chat:
        api = endpoint(chat, store)
        assert {item["source_id"]: item for item in await page(api, 100)} == saved
        results = []
        requests = [say(chat, f"ask-{i}", query) for i, (_, query, _) in enumerate(PAGED)]
        for i, (_, _, expected) in enumerate(PAGED):
            result = memory_answer(await call(api, requests[i]))
            refs = answer_references(result)
            right = [{"memory_id": saved[f"wanted-{i}"]["memory_id"], "revision": 1}]
            if refs and (refs != right or expected not in answer_text(result)):
                results.append(f"wrong-{i}")
            elif refs == right and result["status"] == "supported":
                results.append("right")
            else:
                results.append(f"missing-{i}")
        print("E-01 paged", results)
        assert results.count("right") >= 9 and not any(r.startswith("wrong") for r in results)
        for i, question in enumerate(
            ("我之前说法语考试在几点？", "我上次提到家里的狗叫什么名字？")
        ):
            answer = memory_answer(await call(api, say(chat, f"negative-{i}", question)))
            assert answer["status"] == "none" and not answer_references(answer)
        rabbit = saved["wanted-4"]
        assert (await call(api, manage(rabbit, "correct", "change", text="我家兔子叫白芍")))["ok"]
        assert (await call(api, manage(saved["wanted-6"], "disable", "stop", purpose="recall")))[
            "ok"
        ]
        await idle(chat)
        assert not model.prompts and not (await view(chat))["usage"]
    async with opened(store, model, seed=False) as chat:
        api = endpoint(chat, store)
        # A new grant on restart changes the command digest. Only the exact
        # original request may replay the receipt, never the old answer.
        conflict = await call(api, say(chat, "ask-4", PAGED[4][1]))
        assert conflict == {"ok": False, "code": "request_conflict"}
        answer = memory_answer(await call(api, requests[4]))
        assert "白芍" in answer_text(answer) and "冬青" not in answer_text(answer)
        assert answer_references(answer) == [{"memory_id": rabbit["memory_id"], "revision": 2}]
        current = next(
            item for item in await page(api, 100) if item["memory_id"] == rabbit["memory_id"]
        )
        review = await call(api, manage(current, "review"))
        assert (await call(api, manage(current, "delete", "drop", claim=review["claim"])))["ok"]
        for i in (4, 6):
            answer = memory_answer(await call(api, requests[i]))
            assert answer["status"] == "none" and not answer_references(answer)
        await idle(chat)
        assert not model.prompts and not (await view(chat))["usage"]
