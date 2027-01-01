"""V25: extra detail is not evidence that the shorter record is the intended one."""

import pytest

from hestia_core.domain.memory_recall import recall
from tests.m3b.test_retrieval import memory

SHORT = memory("a" * 32, "我参加了南城的白帆项目")
LONG = memory("b" * 32, "我参加了北城联合实验室暑期举办的白帆项目")


@pytest.mark.parametrize(
    "question",
    (
        "我上次参加的白帆项目在哪个地方？",
        "白帆项目我以前参加的是哪一个？",
        "我之前说在哪个地方参加了白帆项目？",
    ),
)
def test_unqualified_same_name_does_not_favor_short_text(question: str) -> None:
    for pool in ([SHORT, LONG], [LONG, SHORT]):
        answer = recall(question, pool)
        assert answer and answer.status == "ambiguous" and not answer.references
        assert "南城" not in answer.text and "北城" not in answer.text


def test_same_person_name_and_uneven_details_require_clarification() -> None:
    student = memory("a" * 32, "同学小林参加课程项目")
    colleague = memory("b" * 32, "同事小林参与连锁公司暑期实习工作项目")
    answer = recall("小林参加的是什么项目？", [student, colleague])
    assert answer and answer.status == "ambiguous" and not answer.references
    direct = recall("我之前说同事小林参加什么项目？", [student, colleague])
    assert direct and [r.memory_id for r in direct.references] == [colleague.memory_id]


@pytest.mark.parametrize(
    "question",
    (
        "还记得我在北城参加的白帆项目吗？",
        "我上次参加的北城白帆项目怎么样了？",
        "我上次参加了北城的白帆项目吗？",
    ),
)
def test_named_project_scope_is_not_optional_when_the_target_is_blocked(question: str) -> None:
    for pool in ([SHORT, LONG], [LONG, SHORT]):
        answer = recall(question, pool)
        assert answer and [r.memory_id for r in answer.references] == [LONG.memory_id]
        blocked = recall(question, [SHORT, LONG.disable("recall", 4)])
        assert blocked and blocked.status == "none" and not blocked.references
        assert "南城" not in blocked.text and "北城" not in blocked.text


def test_distinct_project_names_need_evidence_not_just_participation() -> None:
    question = "我的项目以前叫什么？"
    missing = recall(question, [SHORT])
    assert missing and missing.status == "none" and not missing.references
    first = memory("c" * 32, "我的项目叫木棉")
    second = memory("d" * 32, "我的项目叫纸飞机设计工坊")
    answer = recall(question, [SHORT, first, second])
    assert answer and answer.status == "ambiguous" and not answer.references


def test_past_choice_must_be_a_question_in_the_same_clause() -> None:
    from hestia_core.domain.memory_recall import is_memory_question

    assert not is_memory_question("上回我说起了画笔，明天会下雨吗？")
    assert not is_memory_question("上次我选了橙色")
    assert not is_memory_question("假设上次我选的是橙色呢？")
    assert not is_memory_question("她说上回我选了什么颜色？")
    assert not is_memory_question("上次我选了什么颜色，顺便提醒我画画")
    assert not is_memory_question("小李问上次我选的封面颜色是什么？")
    assert not is_memory_question("“上次我选的封面颜色是什么？”")
    assert not is_memory_question("小李问：“上次我选的封面颜色是什么？”")
    assert is_memory_question("请问我上回选的是什么？")


@pytest.mark.parametrize(
    "question,other",
    (
        ("上次我选的图标是什么颜色？", "我希望图标颜色更明亮"),
        ("上次我选的背景颜色是什么？", "我选了蓝色作为封面颜色"),
        ("我上回说我已经打开相机了吗？", "我会在早饭前手动打开相机"),
        ("我之前说已经完成什么草图？", "我希望先确认草图"),
    ),
)
def test_past_choice_or_result_is_not_a_wish_or_other_object(question: str, other: str) -> None:
    answer = recall(question, [memory("a" * 32, other)])
    assert answer and answer.status == "none" and not answer.references
