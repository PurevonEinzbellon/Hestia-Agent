"""Current answers and cumulative, versioned usage receipts are independent."""

from dataclasses import dataclass, field, replace

from hestia_core.domain.control import Message
from hestia_core.domain.speech import claims_effect, restriction

MODEL = "deepseek-flash"
OUTPUT_LIMIT = 512
MAX_TRIES = 3
MAX_CONTEXT = 12000
DRAFT = (
    "你是 Hestia 的只读提醒拟稿助手。只输出一条中文纯文本，格式：原文时间表达+提醒我+原文事项。"
    "例如输入「明天下午三点能叫我交材料吗」，只返回「明天下午三点提醒我交材料」。"
    "时间和事项只能逐字摘抄，不可推测；若条件、否定、多项、截止、缺失或不明确，只输出「需澄清」。"
    "无工具权限，不得声称已登记。"
)
PERSONA = (
    "你是私人管家 Hestia，亲切、细心、有判断。用简短自然的中文回答。"
    "优先回应明确感受，不强行祝贺；用户转向分析时再分析。尊重否定、例外和表达要求。"
    "只能谈话，没有工具、实时信息、外部行动或长期记忆。不要声称已执行、已记住或会提醒。"
    "本机委托由独立回执说明。遇到不清的要求只提一个澄清问题，不写虚构结果。"
)


@dataclass(frozen=True)
class Part:
    intent: str
    kind: str
    label: str
    target: str | None = None
    revision: int | None = None


@dataclass(frozen=True)
class Turn:
    request_id: str
    text: str
    anchor: int
    zone: str
    received: int
    parts: tuple[Part, ...]
    question: str = ""
    parent: str | None = None
    status: str = "local"
    reason: str = ""
    answer: str = ""
    binding: str = ""
    claim: str = ""
    tries: int = 0


@dataclass(frozen=True)
class Usage:
    prompt: int
    completion: int
    cached: int | None = None
    reasoning: int | None = None

    def __post_init__(self) -> None:
        for value in (self.prompt, self.completion, self.cached, self.reasoning):
            if value is not None and (type(value) is not int or not 0 <= value <= 10**9):
                raise ValueError("invalid_meter")
        if (
            self.prompt is None
            or self.completion is None
            or (self.cached or 0) > self.prompt
            or (self.reasoning or 0) > self.completion
        ):
            raise ValueError("invalid_meter")

    @property
    def total(self) -> int:
        return self.prompt + self.completion


@dataclass(frozen=True)
class Attempt:
    attempt_id: str
    request_id: str
    binding: str
    route: str
    started: int
    reserve: int
    number: int
    model: str = MODEL
    sent: bool = False
    outcome: str = "pending"
    version: int = 0
    usage: Usage | None = None
    # Only a confirmed bill, never a token-based estimate. Currency is explicit.
    micros: int | None = None
    currency: str | None = None

    @property
    def reference_nanos(self) -> tuple[int, int] | None:
        # USD per billionth, Flash public tariff as of 2026-12-22.
        if not self.usage or self.usage.cached is None:
            return None
        u = self.usage
        low = 150 * (u.prompt - (u.cached or 0)) + 3 * (u.cached or 0) + 600 * u.completion
        return low, low * 2

    @property
    def held(self) -> int:
        return self.reserve if self.usage is None else 0

    def settle(
        self,
        version: int,
        usage: Usage | None,
        micros: int | None = None,
        currency: str | None = None,
    ) -> Attempt:
        if type(version) is not int or version < 1 or version > 2147483647:
            raise ValueError("invalid_meter")
        if (micros is None) != (currency is None) or (
            micros is not None
            and (
                type(micros) is not int
                or not 0 <= micros <= 10**15
                or currency not in ("USD", "CNY", "TEST")
            )
        ):
            raise ValueError("invalid_meter")
        if version < self.version:
            return self
        updated = replace(self, version=version, usage=usage, micros=micros, currency=currency)
        if version == self.version and updated != self:
            raise ValueError("receipt_conflict")
        return updated


def admissible(*, current: bool, claim: bool, scope: bool) -> bool:
    return current and claim and scope


@dataclass(frozen=True)
class Response:
    answer: str = ""
    usage: Usage | None = None
    error: str = ""


@dataclass(frozen=True)
class Prompt:
    question: str
    history: tuple[tuple[str, str], ...] = ()
    instructions: str = field(default=PERSONA, repr=False)

    def messages(self) -> list[Message]:
        if self.instructions not in (PERSONA, DRAFT) or restriction(self.question):
            raise ValueError("restricted_context")
        if self.instructions == DRAFT and self.history:
            raise ValueError("restricted_context")
        result: list[Message] = [{"role": "system", "content": self.instructions}]
        for question, answer in self.history:
            if restriction(question) or restriction(answer) or claims_effect(answer):
                raise ValueError("restricted_context")
            result.extend(
                [{"role": "user", "content": question}, {"role": "assistant", "content": answer}]
            )
        result.append({"role": "user", "content": self.question})
        return result

    def reserve(self) -> int:
        # UTF-8 planning allowance, including message framing. Never a quoted price.
        size = sum(len(str(m["content"]).encode("utf-8")) + 64 for m in self.messages())
        if size > MAX_CONTEXT:
            raise ValueError("context_limit")
        return size + OUTPUT_LIMIT
