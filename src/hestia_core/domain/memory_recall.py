"""One-shot, local-only answers to explicit questions about saved memories."""

import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from math import log, sqrt

from hestia_core.domain.memory import Memory, fact_key

_QUESTION = re.compile(
    r"(?:[?？]|什么|哪(?:个|位|里|天|种|次)|几(?:点|号|次)|多少|吗|呢|是否|是不是|有没有)"
)
_DIRECT_RECALL = re.compile(
    r"(?:还记得|记得我|我告诉你|我(?:之前|以前|上次|那天|那次|哪次|昨天|当时|曾经|刚才)(?:说|告诉|提)|"
    r"(?:之前|以前|上次|那天|那次|昨天).{0,8}我(?:说|告诉|提)|我说过)"
)
_DIRECT_QUOTE_REQUEST = re.compile(
    r"把我(?:之前|以前|上次|那天|那次)?的?(?:原话|原句).{0,8}(?:念|读|复述|说出来|找出来)"
)
_SELF_RECALL = re.compile(
    r"(?:我|我的).{0,36}(?:上次|之前|以前|那天|那次|那回|当时|第一次|首次|曾经|一直|总是)"
    r"|那(?:次|天|回).{0,10}我"
)
_PERSON_RELATION = re.compile(
    r"[\u3400-\u9fff]{2,4}(?:参加|参与|加入|负责|做过|做的).{0,8}(?:什么|哪).{0,5}(?:项目|课程|比赛|工作)"
)
_NO_RECALL = re.compile(r"假如|假设|如果|比如|例如|举例|听说|引用|转述|我朋友说|她说|他说")
_MIXED_ACTION = re.compile(r"顺便|提醒|安排|取消|新增|删除|更正|停用|设置|同时|此外|并且|再帮我")
_CLAUSE_BREAK = re.compile(r"[，,。；;！!]+")
_NGRAM_STOP = {
    "什么",
    "哪个",
    "哪位",
    "哪里",
    "哪天",
    "哪种",
    "哪次",
    "几次",
    "多少",
    "是否",
    "是不是",
    "有没有",
    "口味",
    "味道",
    "原话",
    "原句",
    "逐字",
    "我",
    "我的",
    "你",
    "你的",
    "之前",
    "以前",
    "上次",
    "那天",
    "那次",
    "当时",
    "曾经",
    "记得",
    "说过",
    "说的",
    "什么时",
}
_CHAR_STOP = set("我你他她的了是在有和与及这那什么吗呢把就而为从到被")
_SPECIFIC_OBJECTS = ("蛋糕", "面包", "饼干", "猫", "狗", "兔子")
_NAMED_ACTOR = re.compile(
    r"(?P<actor>(?:同事|同学|朋友)[\u3400-\u9fff]{1,4}|^(?!我|你)[\u3400-\u9fff]{2,4})"
    r"(?:参加|加入|负责|做过|做的)"
)
_ATTRIBUTE_HINTS = (
    (re.compile(r"口味|味道|咸淡|什么味"), "口味"),
    (re.compile(r"哪里|在哪|什么地方|地点|地址"), "地点"),
    (re.compile(r"哪天|什么时候|几点|时间"), "时间"),
)


@dataclass(frozen=True)
class MemoryReference:
    memory_id: str
    revision: int


@dataclass(frozen=True)
class MemoryAnswer:
    text: str
    status: str
    references: tuple[MemoryReference, ...] = ()


@dataclass(frozen=True)
class _Candidate:
    memory: Memory
    score: float
    overlap: int


def _normalize(text: str) -> str:
    normalized = unicodedata.normalize("NFKC", text).casefold()
    for source, target in (
        ("参与", "参加"),
        ("告诉过", "说过"),
        ("首次", "第一次"),
        ("自己", "独立"),
        ("烘焙", "做成"),
    ):
        normalized = normalized.replace(source, target)
    return normalized


def is_memory_question(text: str) -> bool:
    """Only standalone, explicit questions can trigger this local retrieval path."""
    normalized = _normalize(text)
    if _NO_RECALL.search(normalized) or _MIXED_ACTION.search(normalized):
        return False
    if _DIRECT_QUOTE_REQUEST.search(normalized):
        return True
    return any(
        _QUESTION.search(clause)
        and (
            _DIRECT_RECALL.search(clause)
            or _SELF_RECALL.search(clause)
            or _PERSON_RELATION.search(clause)
        )
        for clause in _CLAUSE_BREAK.split(normalized)
    )


def _grams(text: str) -> set[str]:
    normalized = _normalize(text)
    result: set[str] = set()
    for chunk in re.findall(r"[\u3400-\u9fff]+", normalized):
        if len(chunk) == 2:
            grams = [chunk]
        else:
            grams = [chunk[index : index + 2] for index in range(len(chunk) - 1)]
        result.update(term for term in grams if term not in _NGRAM_STOP)
        result.update(character for character in chunk if character not in _CHAR_STOP)
    result.update(re.findall(r"[a-z0-9]{2,}", normalized))
    return result


def _object_conflict(question: str, fact: str) -> bool:
    # Topic overlap is not evidence that the speaker, polarity or object agrees.
    if "喜欢" in question and ("喜欢" not in fact or ("不喜欢" in question) != ("不喜欢" in fact)):
        return True
    if any(noun in question and noun not in fact for noun in _SPECIFIC_OBJECTS):
        return True
    if _PERSON_RELATION.search(question) and (actor := _NAMED_ACTOR.search(question)):
        if actor["actor"] not in fact:
            return True
    if "考试" in question:
        if "考试" not in fact:
            return True
        prefix = question.partition("考试")[0]
        subject = re.split(r"说过?|提到|告诉你|我|通过了?|考过了?|[，,:]", prefix)[-1].removeprefix(
            "的"
        )
        if subject and not re.search(r"什么|哪|这次|那次|之前|上次|以前|第一次", subject):
            return subject not in fact
    return False


def _candidates(question: str, memories: Sequence[Memory]) -> list[_Candidate]:
    query = _grams(question)
    if not query:
        return []
    rows = [(item, _grams(item.fact)) for item in memories if not item.recall_blocked]
    rows = [
        (item, terms) for item, terms in rows if terms and not _object_conflict(question, item.fact)
    ]
    if not rows:
        return []
    document_frequency: dict[str, int] = {}
    for _, terms in rows:
        for term in terms:
            document_frequency[term] = document_frequency.get(term, 0) + 1

    def weight(term: str) -> float:
        return 1.0 + log((len(rows) + 1) / (document_frequency.get(term, 0) + 1))

    query_weight = sum(weight(term) for term in query)
    results: list[_Candidate] = []
    for item, terms in rows:
        common = query.intersection(terms)
        if len(common) < 2:
            continue
        overlap_weight = sum(weight(term) for term in common)
        record_weight = sum(weight(term) for term in terms)
        score = overlap_weight / sqrt(query_weight * record_weight)
        if score >= 0.16:
            results.append(_Candidate(item, score, len(common)))
    return sorted(
        results,
        key=lambda candidate: (-candidate.score, -candidate.overlap, candidate.memory.memory_id),
    )


def _answer_text(question: str, item: Memory) -> tuple[str, str]:
    normalized_question = _normalize(question)
    fact = item.fact
    reported = (
        f"据本机保留的经历摘要，你{fact.removeprefix('我')}。"
        if item.reason == "experience"
        else f"据你明确保存的本机记忆：{fact}。"
    )
    if re.search(r"原话|原句|逐字", normalized_question):
        label = "经历摘要" if item.reason == "experience" else "明确记忆"
        return f"我没有保存那段对话的逐字原话；目前只留着这条{label}：{fact}。", "partial"
    if re.search(r"第一次就|第一次尝试|初次尝试|一开始", normalized_question):
        return f"我能确认这条记录：{fact}。但它没有说明你第一次尝试时是否就成功。", "partial"
    if "甜点" in normalized_question and "蛋糕" in fact:
        return f"我能确认：{fact}。但这条记忆不能证明它是你首次做成的甜点。", "partial"
    for hint, label in _ATTRIBUTE_HINTS:
        has_time_detail = bool(
            re.search(
                r"(?:上午|下午|晚上|凌晨|周[一二三四五六日天]|星期[一二三四五六日天]|\d{1,2}点|[一二三四五六七八九十]+点)",
                fact,
            )
        )
        has_place_detail = bool(
            re.search(r"(?:公园|图书馆|学校|公司|城市|住在|去过|在家|在校)", fact)
        )
        if (
            hint.search(normalized_question)
            and not hint.search(fact)
            and not (label == "时间" and has_time_detail or label == "地点" and has_place_detail)
        ):
            return f"我找到的记录是：{fact}。这条记录没有记下{label}。", "partial"
    return reported, "supported"


def recall(
    text: str, memories: Sequence[Memory], *, asked: datetime | None = None
) -> MemoryAnswer | None:
    """Return a transient, evidence-bound answer, or None when the input is not recall."""
    if not is_memory_question(text):
        return None
    # Legacy automatic and explicit twins may have different dates and bans.
    # Filter by the same narrow identity used at admission, before date slicing.
    blocked = {fact_key(m.fact) for m in memories if m.recall_blocked}
    if blocked:
        memories = [m for m in memories if not m.recall_blocked and fact_key(m.fact) not in blocked]
    if re.search(r"(?:昨天我|我昨天)(?:说|提到|告诉)", text):
        # This is the time of the statement, not an inferred date of the event.
        if asked is None or asked.tzinfo is None:
            return MemoryAnswer("需要提问时的本地日期才能核对昨天的陈述。", "none")
        yesterday = asked.date() - timedelta(days=1)
        memories = [
            item
            for item in memories
            if datetime.fromtimestamp(item.fact_at, asked.tzinfo).date() == yesterday
        ]
    candidates = _candidates(text, memories)
    if not candidates:
        if re.search(r"原话|原句|逐字", _normalize(text)):
            return MemoryAnswer(
                "我没有保存对话的逐字原话；给我一个事件线索，我才能核对现有记忆。", "none"
            )
        return MemoryAnswer(
            "当前允许用于问答的本机记忆里没有足够依据；这不代表事情从未发生。", "none"
        )
    best = candidates[0]
    ties = [item for item in candidates if best.score - item.score < 0.035]
    if len(ties) > 1:
        return MemoryAnswer(
            "有多条同样相关的记忆，我不替你猜是哪一条。请补充一个能区分对象或时间的线索。",
            "ambiguous",
        )
    answer, status = _answer_text(text, best.memory)
    return MemoryAnswer(
        answer,
        status,
        (MemoryReference(best.memory.memory_id, best.memory.revision),),
    )
