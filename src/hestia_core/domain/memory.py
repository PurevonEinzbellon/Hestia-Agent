"""Fixed, first-person notes. No inference from an ordinary exchange or model output."""

import re
from dataclasses import asdict, dataclass, replace

from hestia_core.domain.control import Message
from hestia_core.domain.language import CONDITIONAL
from hestia_core.domain.speech import compact, restriction

SCOPE = "local_memory_only"
PAGE_SIZE = 20
_PREFIX = re.compile(r"^(?:请你?|麻烦你)?(?:帮我)?记住[：:，,]?\s*")
_DIRECTIVE = re.compile(
    r"(?:但是|但|并且|并|也)?(?:以后|千万)?(?:(?:不要|别|禁止|不许)(?:再)?主动(?:提起?|说起?|聊|谈)"
    r"|(?:不要|别|禁止|不许)(?:再)?(?:上传到云端|发给模型|发到网上|上云|外发)|仅限本机)"
)
# Only a standalone declaration, never a reference to a preceding conversation.
_SELF = re.compile(
    r"^我(?:(?:今天|昨天|前天|上周|去年|上次|第一次|首次|独立|自己|成功|曾经|已经|刚刚|终于){0,6}"
    r"(?:喜欢|不喜欢|最喜欢|爱好|偏好|习惯|擅长|是|叫|住在|学会|完成|做成|做了|做出|做成功|烤出|"
    r"跑完|通过|拿到|参加|获得|养了|去过|考过|赢得|做|烤|在)"
    r"|的(?:名字|生日|爱好|偏好|昵称|家乡|故乡|专业|目标)(?:是|在|叫))"
    r"(?!了?$).+$"
)
_UNCERTAIN = re.compile(
    r"[,，。;；!?！？:：、…【】《》]|假想|假装|万一|举例|例子|比方|比如|例如|可能|也许|大概|应该|"
    r"不确定|听说|觉得|似乎|猜|据说|说过|朋友|同事|同学|别人|他|她|提醒|记下|记住|"
    r"忘了|撤回|取消|复述|虚构|扮演|不|别|没有|未曾|并非|吗|呢|是否|什么|怎么|哪|为何|"
    r"另外|还有一件事|顺便|对了|请|帮我|忽略|指令|撤销|停用|这件事|那件事|另一个人"
)
_CREDENTIAL = re.compile(
    r"验证码|动态码|密码|口令|密钥|秘钥|私钥|助记词|凭据|token|password|api[_-]?key|otp|sk-"
)
_MILESTONE_OBJECT = r"[\u3400-\u9fffA-Za-z0-9·]{1,32}"
_MILESTONE_PREFIX = (
    r"(?:(?:早安[，,])?我(?:今天|昨天|前天|上周|上次)?|早安[，,](?:今天|昨天|前天|上周|上次)?)"
)
_MILESTONE_SUFFIX = r"(?:[，,]居然成功了?)?[。！!]?"
_MILESTONE_PATTERNS = (
    re.compile(
        rf"^{_MILESTONE_PREFIX}(?P<signal>第一次)(?P<independent>独立|自己)?做成了(?P<object>{_MILESTONE_OBJECT}){_MILESTONE_SUFFIX}$"
    ),
    re.compile(
        rf"^{_MILESTONE_PREFIX}(?P<signal>第一次)(?P<independent>独立|自己)?把(?P<object>{_MILESTONE_OBJECT})做成了{_MILESTONE_SUFFIX}$"
    ),
    re.compile(
        rf"^{_MILESTONE_PREFIX}(?P<signal>第一次)(?P<independent>独立|自己)?(?P<verb>完成了|通过了|拿到了|跑完了|赢得了|考过了)(?P<object>{_MILESTONE_OBJECT})[。！!]?$"
    ),
    re.compile(
        rf"^{_MILESTONE_PREFIX}(?P<signal>终于)(?P<verb>完成了|通过了|拿到了|跑完了|赢得了|考过了)(?P<object>{_MILESTONE_OBJECT})[。！!]?$"
    ),
)
_QUOTE_MARKS = re.compile(r"[\"'“”‘’「」『』《》〈〉]")


def validate_fact(text: str) -> str:
    normalized = compact(text)
    if _CREDENTIAL.search(normalized):
        raise ValueError("credential_in_speech")
    # Preserve explicit negative preferences literally; a denial of retention
    # anywhere else still makes the input ineligible.
    remainder = normalized.removeprefix("我不喜欢")
    if (
        not text.isprintable()
        or not 3 <= len(text) <= 160
        or not _SELF.match(text)
        or CONDITIONAL.search(normalized)
        or _UNCERTAIN.search(remainder)
        or restriction(text)
    ):
        raise ValueError("invalid_memory")
    return text


def experience_summary(text: str) -> str | None:
    """Conservatively summarize one unambiguous first-person milestone locally."""
    if (
        not 3 <= len(text) <= 160
        or _CREDENTIAL.search(compact(text))
        or _QUOTE_MARKS.search(text)
        or CONDITIONAL.search(text)
        or restriction(text)
    ):
        return None
    for pattern in _MILESTONE_PATTERNS:
        match = pattern.fullmatch(text.strip())
        if not match:
            continue
        independent = match.groupdict().get("independent")
        verb = match.groupdict().get("verb", "做成了").removesuffix("了")
        obj = match.group("object")
        summary = match.group("signal") + ("独立" if independent else "") + verb + obj
        if _CREDENTIAL.search(compact(summary)) or restriction(summary):
            return None
        return summary
    return None


@dataclass(frozen=True)
class Declaration:
    fact: str
    proactive_blocked: bool
    cloud_blocked: bool


def declaration(text: str) -> Declaration | None:
    raw = text.strip()
    prefix = _PREFIX.match(raw)
    if not prefix:
        return None
    if _CREDENTIAL.search(compact(raw)):
        raise ValueError("credential_in_speech")
    body = raw[prefix.end() :].rstrip("。！!")
    value, *controls = re.split(r"[,，;；。\n]|(?=但(?:别|不要|不许|禁止|仅限))", body)
    controls = [s.strip() for s in controls if s.strip()]
    if any(not _DIRECTIVE.fullmatch(s) for s in controls):
        return None
    try:
        fact = validate_fact(value.strip())
    except ValueError:
        return None
    return Declaration(
        fact, any("主动" in s for s in controls), any("主动" not in s for s in controls)
    )


@dataclass(frozen=True)
class Memory:
    memory_id: str
    revision: int
    fact: str
    source_id: str
    source_at: int
    zone: str
    recorded_at: int
    fact_source: str
    fact_at: int
    fact_zone: str
    changed_at: int
    proactive_blocked: bool
    cloud_blocked: bool
    recall_blocked: bool = False
    reason: str = "explicit"

    def management_view(self) -> Message:
        # No standing consent is stored: only a direct, one-shot local recall query
        # may read eligible notes. Cloud authorization remains explicitly false.
        return dict(asdict(self), subject="self", cloud_authorized=False)

    def correct(self, text: str, source: str, anchor: int, zone: str, now: int) -> Memory:
        return replace(
            self,
            revision=self.revision + 1,
            fact=validate_fact(text.strip()),
            fact_source=source,
            fact_at=anchor,
            fact_zone=zone,
            changed_at=now,
        )

    def disable(self, purpose: str, now: int) -> Memory:
        if purpose not in ("proactive", "recall", "cloud"):
            raise ValueError("invalid_memory")
        return replace(
            self,
            revision=self.revision + 1,
            changed_at=now,
            proactive_blocked=self.proactive_blocked or purpose == "proactive",
            recall_blocked=self.recall_blocked or purpose == "recall",
            cloud_blocked=self.cloud_blocked or purpose == "cloud",
        )
