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
_SELF_DETAIL = re.compile(
    r"我(?:的?(?!的|室友|舍友|邻居|家人|爸|妈|父亲|母亲|哥哥?|姐姐?|弟弟?|妹妹?|儿子|女儿|孩子|老师|同桌)"
    r"(?:(?!的)[\u3400-\u9fffA-Za-z0-9]){0,16}考试(?:时间)?(?:改到|改在|定在|在)"
    r"(?=[^，。；]*(?:[天点日号时]|周[一二三四五六日天]|星期[一二三四五六日天]))"
    r"[周星期礼拜一二三四五六日天今明后上下个年月号午早晚凌晨点时分半零两七八九十0-9]{2,24}"
    r"|家(?:的)?(?:猫咪?|狗狗?|兔子|小猫|小狗)(?:名叫|叫|的名字是)[\u3400-\u9fffA-Za-z0-9·]{1,16}"
    r"|(?:收藏|(?:准备|打算|计划)(?:给(?:妈妈|爸爸|家人|自己|父母))?买)(?!了?$)[\u3400-\u9fffA-Za-z0-9· ]{1,48})"
)
# Only after a direct retention request or a reviewed correction, never an
# automatic signal. Preserve the wording of a wish/plan, not a completed action.
_LABEL = r"[\u3400-\u9fffA-Za-z0-9][\u3400-\u9fffA-Za-z0-9· ._-]{0,47}"
_PROJECT_NOTE = re.compile(
    rf"我(?:的(?:项目|应用|作品|工具)(?:名称)?(?:叫|名为|是){_LABEL}"
    rf"|的(?:电脑|平板|手机|主机|笔记本|(?i:mac))保持{_LABEL}"
    rf"|希望{_LABEL}更[\u3400-\u9fff]{{1,8}}"
    rf"|希望(?:先确认|修正的是){_LABEL}"
    rf"|希望{_LABEL}根据{_LABEL}(?:判断|切换)"
    rf"|可以接受先{_LABEL}再{_LABEL}"
    rf"|更看重(?:的是)?{_LABEL}而不是{_LABEL}"
    rf"|(?:选了|选用|选择了|采用了){_LABEL}(?:作为|用作){_LABEL}"
    rf"|会在{_LABEL}[前后](?:手动|自己)?(?:打开|启动|查看|检查|使用){_LABEL}"
    rf"|已完成(?!了?$)了?{_LABEL}"
    r"|(?:第一次|首次)(?:独立|自己)?把[\u3400-\u9fffA-Za-z0-9·]{1,32}做成了)"
)
_OTHER_OR_COMMAND = re.compile(
    r"你|咱|我们|对方|室友|家人|父母|老师|老板|它|该应用|这个|那个|"
    r"并|但|然后|接着|再帮|同时|删除|上传|发送|执行|运行命令|授权|帮忙|通知|转发|也要|给我|"
    r"还要|发出|传出|外发|上云|禁用|禁止|停催|问问|似的|的话|假定|声称|据称|引用|举个例|"
    r"同桌|邻居|同伴|爸|妈|姐|哥|弟|妹|联系|转告|告诉|删掉|安排|算了|作废|记得|"
    r"发给|传给|发往|发到|先给|发邮件|分享给|给大家|转交|寄给|发我"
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
_COMPACT_MILESTONE = re.compile(
    rf"(?P<lead>第一次(?:独立|自己)?|终于)(?P<verb>做成|完成|通过|拿到|跑完|赢得|考过)"
    rf"(?P<object>{_MILESTONE_OBJECT})"
)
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
    project = _PROJECT_NOTE.fullmatch(text) and not _OTHER_OR_COMMAND.search(normalized)
    if project and normalized.startswith("我更看重"):
        # Exempt the comparison itself, never a further denial or restriction.
        remainder = remainder.replace("而不是", "", 1)
    if (
        not text.isprintable()
        or not 3 <= len(text) <= 160
        or not (_SELF.match(text) or _SELF_DETAIL.fullmatch(text) or project)
        or CONDITIONAL.search(normalized)
        or _UNCERTAIN.search(remainder)
        or restriction(text)
    ):
        raise ValueError("invalid_memory")
    return text


def experience_summary(text: str) -> str | None:
    """Conservatively summarize one unambiguous first-person milestone locally."""
    if _OTHER_OR_COMMAND.search(compact(text)):
        return None
    return _milestone_summary(text)


def _milestone_summary(text: str) -> str | None:
    """Keep legacy identities stable even if new captures require stronger evidence."""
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
        try:
            validate_fact(expand_summary(summary))
        except ValueError:
            return None
        return summary
    return None


def expand_summary(text: str) -> str:
    """Reconstruct only the grammatical subject/aspect of a known local template."""
    if match := _COMPACT_MILESTONE.fullmatch(text):
        return "我" + match["lead"].replace("自己", "独立") + match["verb"] + "了" + match["object"]
    return text


def fact_key(text: str) -> str:
    """No fuzzy equivalence between arbitrary facts or between principals."""
    if text.startswith("我首次"):
        text = "我第一次" + text.removeprefix("我首次")
    if "第一次" not in text and "终于" not in text:
        return text
    if text.startswith("我") and (summary := _milestone_summary(text)):
        return expand_summary(summary)
    body = text.removeprefix("我")
    return expand_summary(body) if _COMPACT_MILESTONE.fullmatch(body) else text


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
        edit_text = expand_summary(self.fact) if self.reason == "experience" else self.fact
        return dict(asdict(self), subject="self", cloud_authorized=False, edit_text=edit_text)

    def correct(self, text: str, source: str, anchor: int, zone: str, now: int) -> Memory:
        candidate = text.strip()
        if self.reason == "experience":
            candidate = expand_summary(candidate)
        return replace(
            self,
            revision=self.revision + 1,
            fact=validate_fact(candidate),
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
