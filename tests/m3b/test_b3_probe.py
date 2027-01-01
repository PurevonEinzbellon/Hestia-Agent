"""Only synthetic material is ever passed to the B3 runner by CI."""

import json
from pathlib import Path

import pytest

from tests.m3b.test_review_holdout import FRESH
from tests.probes.b3 import plan, run, supported

GOLD = (
    "我的专业是建筑学",
    "第一次独立做成竹篮",
    "我收藏旧车票",
    "我不喜欢茴香",
    "终于通过潜水测验",
    "我家小狗叫麦芽",
    "我的昵称是海棠",
    "第一次跑完环湖越野赛",
    "我准备给爸爸买一架望远镜",
    "第一次拿到摄影奖学金",
)


def fixture() -> list[list[str]]:
    return [
        ["explicit" if source.startswith("记住") else "experience", source, q, key, fact]
        for (source, q, key), fact in zip(FRESH, GOLD, strict=True)
    ]


def test_restarted_full_matrix_and_redacted_output(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("tempfile.tempdir", str(tmp_path))
    rows = [row + ["今天随便聊聊呀"] for row in fixture()]
    result = run(plan(rows), shift=25)
    assert result["matrix_checks_met"] and result["originals"]["stored"] == []
    natural = result["original_queries"]
    assert natural["unchanged"] and not natural["model_requests"]
    assert all(o["absent"] for o in natural["observations"].values())
    assert result["stored"] == result["correct"] == len(result["gains"]) == 10
    assert result["sql"]["two_fences"] and result["sql"]["turns"] == 0
    assert all(o["absent"] for o in result["off"]["observations"].values())
    assert all(v["cited"] == [k] for k, v in result["on"]["observations"].items())
    payload = json.dumps(result, ensure_ascii=False)
    assert not any(field in payload for row in rows for field in row[1:])
    assert not list(tmp_path.glob("hestia-b3-*"))


def test_realistic_missed_capture_stays_in_denominator() -> None:
    rows = fixture()
    rows[1] = ["experience", "我已完成布景搭建", "我之前说搭建了什么？", "布景", "已完成布景搭建"]
    result = run(plan(rows))
    assert result["stored"] == result["correct"] == 9
    assert not result["matrix_checks_met"] and "P02" not in result["gains"]
    assert result["on"]["observations"]["P02"]["status"] == "none"


def test_reject_duplicate_incomplete_and_leaked_answers_and_separate_explicit_arm() -> None:
    rows = fixture()
    for broken in (rows[:-1], [rows[0]] * 10, [row + [""] for row in rows]):
        with pytest.raises(ValueError):
            plan(broken)
    leaked = fixture()
    leaked[0][2] += " 建 筑 学？"
    with pytest.raises(ValueError):
        plan(leaked)
    explicit = [
        [
            "explicit",
            "记住：" + row[1].removeprefix("记住").removeprefix("："),
            *row[2:4],
            row[1].removeprefix("记住").removeprefix("："),
        ]
        for row in rows
    ]
    with pytest.raises(ValueError):
        plan(explicit)
    result = run(plan(explicit, explicit_only=True))
    assert result["replay_checks_met"] and not result["matrix_checks_met"]


def test_neither_a_correct_keyword_nor_a_stale_reference_is_enough() -> None:
    item = dict(fact="我的昵称是兰花", reason="explicit", memory_id="abc", revision=2)
    answer = dict(
        status="supported",
        text="据你明确保存的本机记忆：我的昵称是兰花。",
        references=[dict(memory_id="abc", revision=2)],
    )
    assert supported(answer, item, "兰花")
    assert not supported(answer | {"text": "你说过‘兰花’"}, item, "兰花")
    assert not supported(answer, item | {"revision": 3}, "兰花")
    assert not supported(answer, item | {"memory_id": "other"}, "兰花")


def test_unrouted_question_fails_even_with_nine_correct_and_no_memory_in_prompt() -> None:
    rows = fixture()
    rows[0][2] = "推荐一些入门教材"
    result = run(plan(rows))
    assert result["stored"] == 10 and result["correct"] == 9
    assert not result["replay_checks_met"] and not result["matrix_checks_met"]
    for mode in ("on", "off"):
        miss = result[mode]["observations"]["P01"]
        assert miss["status"] == "unrouted" and miss["model_requests"] == 1
        assert miss["model_question_only"] and not result[mode]["checks"]["no_model"]
    assert result["sql"]["attempts"] == result["sql"]["question_turns"] == 2


# Synthetic set composed after the B3 project-note rule freeze, now a regression.
PROJECT_CASES = (
    ("记住：我的作品名为鹤影", "我上回说我的作品名是什么？", "鹤影", None),
    ("记住：我选了橄榄绿作为墙面颜色", "上次我选的墙面是什么颜色？", "橄榄绿", None),
    (
        "我第一次自己把钟表做成了",
        "上回我提起首次独立做成的物品是什么？",
        "钟表",
        "第一次独立做成钟表",
    ),
    ("记住：我会在练琴前手动打开节拍器", "我以前说练琴前要打开什么？", "节拍器", None),
    ("我终于拿到了帆板证书", "我之前说终于拿到哪种证书？", "帆板", "终于拿到帆板证书"),
    ("记住：我更看重舒适度而不是外形", "我上次提过更看重什么而不是外形？", "舒适度", None),
    ("记住：我的手机保持静音", "还记得我说手机保持什么状态吗？", "静音", None),
    ("记住：我希望先确认排版", "我上次说希望先确认什么？", "排版", None),
    (
        "我第一次赢得了校刊征文奖",
        "以前我提过首次赢得了哪个奖项？",
        "校刊征文奖",
        "第一次赢得校刊征文奖",
    ),
    ("记住：我可以接受先缩放再裁剪", "我上次说可以接受先缩放再做什么？", "裁剪", None),
)


def project_fixture() -> list[list[str]]:
    return [
        [
            "experience" if summary else "explicit",
            line,
            question,
            key,
            summary or line.removeprefix("记住："),
        ]
        for line, question, key, summary in PROJECT_CASES
    ]


def test_new_project_and_milestone_mix_with_expired_history() -> None:
    report = run(plan(project_fixture()), shift=25)
    assert report["matrix_checks_met"] and report["explicit_count"] == 7
    assert report["correct"] == 10
