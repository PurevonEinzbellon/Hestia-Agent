"""Local speech boundaries. A chat grant never authorizes memory operations."""

import re
import unicodedata
from enum import Enum

from hestia_core.domain.language import STYLE, clause_body, split


class Restriction(Enum):
    LOCAL = "已按本机限制处理，本条未发给模型。"
    MEMORY = (
        "本条未发给模型，未写入记忆。请单独说“记住：我喜欢烘焙”这类本人陈述，或到「记忆」管理。"
    )
    MANAGE = "本条未发给模型。请到「记忆」选择具体条目查看或操作，未改动记忆或旧对话。"
    TOPIC = (
        "本条未发给模型。不支持猜测主动话题的对象。请到「记忆」选择具体条目，未更改旧对话的续接资格。"
        "如需停用某段旧对话，请引用它并明确说“忘掉这件事”。"
    )
    CLARIFY = "本条未发给模型。请说明要限制的内容或范围；也可勾选“新输入仅本机处理”。"
    REFERENCE = "本条未发给模型。请用“接着说”引用要停用的旧对话，未删除或停用其他对话。"
    HISTORY = (
        "本条未发给模型。已停止旧对话的续接、重试和未交付回答。"
        "未删除本机记录；长期记忆请到「记忆」单独处理。已发内容无法收回。"
        "要停用后续新对话的模型，请到「模型与用量」撤销全部授权。"
    )


def compact(text: str) -> str:
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def validate_speech(text: str) -> None:
    """Apply one admission boundary before replay, recall, or ordinary routing."""
    if not text.strip() or not text.replace("\n", "").isprintable():
        raise ValueError("invalid_command")
    if re.search(r"sk-[a-z0-9_-]{12,}", compact(text)):
        raise ValueError("credential_in_speech")


# Inspect the whole submission, not just the fragments chosen for the prompt.
# Deliberately do not cap the distance between a prohibition and its object.
_DENY = re.compile(
    r"(?<![特分识区差])别|不要|不准|不许|禁止|不可以|不能|不得|不用|不想|拒绝|不让|不允许|勿|无需|停止|关闭|撤销|停用|"
    r"不(?:给|向|发|传|上|联|外|调用|使用|接入|走|交给)"
)
_EXPORT = re.compile(
    r"上传|上云|云端|云上|云模型|联网|外发|外传|出网|离开(?:本机|本地|电脑)|"
    r"网上|互联网|公网|网络上|在线处理|云服务|出本机|出本地|"
    r"发送|(?:发|传)(?:给|到|往|去|出|上网)|(?:往外|向外|对外)(?:发|传|说|讲|透露|分享)|"
    r"公开|泄露|泄漏|外泄|透露|传开|扩散|转发|分享出去|(?:跟|对|给|告诉|让)(?:其他人|别人|任何人|外人|旁人)|"
    r"提交给|交给|模型|deepseek|第三方|服务器|远程"
)
_DEVICE = re.compile(
    r"(?:只|仅|限|留|就在|只允许|只保留|只用)(?:在|能在|到|用|限于?|留在|允许在)?(?:本机|本地|这台电脑|离线)|"
    r"(?:本机|本地|离线)(?:处理|专用|模式)|(?:local|offline)-?only"
)
_PAST = re.compile(
    r"之前|此前|刚才|上次|前文|这段|那段|历史|旧稿|对话|记录|以后|今后|不再|撤销|停用|停止"
)
_FORGET_COMMAND = re.compile(
    r"(?P<request>(?:我)?希望你|请你?|麻烦你?|帮我)?(?:你)?(?:先|就|直接|还是|干脆)?"
    r"(?:(?:把|将)[^;。,:!]+忘了|(?:(?:把|将)[^;。,:!]+)?(?:忘掉|遗忘|忘记(?!提醒))(?!了))"
)
_FORGET_SCOPE = re.compile(
    r"之前|刚才|此前|上次|前面|前文|对话|聊天|记录|事情|件事|的事|那次|[这那][段条]|吧$"
)
_FORGET_UNCLEAR = re.compile(r"忘掉|遗忘|忘记(?!提醒)")
_QUESTION = re.compile(r"\?|[吗么]$|能不能|能否|可否|可以|能帮")
_WITHDRAW = re.compile(
    r"你记错|我(?:刚才)?说错了|"
    r"(?:别|不要|不许|禁止|不准|停止|不再)(?:再)?(?:提(?!醒|交|示|供|取|前|高|问|了)|说起|引用|沿用)|"
    r"(?:删除|删掉|抹去|移除|清除|清空|擦除|更正|纠正|修改|撤回).*(?:记忆|对话|记录|聊天|这件事|那件事|刚才|前文)|"
    r"(?:记忆|对话|聊天记录).*(?:删除|删掉|清除|清空|撤回|更正|纠正)"
)
_KEEP = re.compile(
    r"(?:别|不要|不许|禁止|不准|不用)(?:再)?(?:(?:把|将)[^;。]*?)?"
    r"(?:忘掉|忘记|忘了(?!提醒)|遗忘|删除|删掉|清除|清空|擦除|抹去|移除)"
)
_TOPIC = re.compile(
    r"(?:别|不要|不许|禁止|不准|不用|不再|停止)(?:再)?主动(?:提(?!醒)|说|聊|谈|问|引用)"
)
_FORGET_LINK = re.compile(
    r"(?:^|[,!:])(?:你)?(?:能不能|能否|可以|能)?(?:请你?|麻烦你?|帮我|你)?"
    r"(?:就|先|还是|干脆)?忘了(?:这|那|刚才|之前|上次|前面|它|吧|$)"
)
_PRIVATE = re.compile(
    r"保密(?!协议|制度|原则|法|性|等级)|只给你看|仅你可见|仅限你我|只限你我|你我之间|不方便透露"
    r"|(?<!我)忘了(?:这|那|刚才|之前|上次|它)|(?:别|勿|不要)(?:再)?声张"
)
_UNCLEAR = re.compile(
    r"^(?:请你?|麻烦你?|你)?(?:先|千万)?(?:别|不许|不要|不准|禁止|不需要|不用|请勿|勿)"
    r"(?!再?提醒|再?催|忘了提醒|取消|改|做了|暂停|恢复|完成)"
)
_MANAGE = re.compile(
    r"(?:停用|禁用|关闭|禁止)(?:问答引用|云端使用|主动提起)|记忆(?:清单|列表|详情|条目|内容|用途|权限|来源|.*(?:停用|禁用|删除|清除|更正|纠正|撤回))"
    r"|(?:这条|那条|我的|本机|长期|关于.*的)记忆"
    r"|(?:列出|查看|看看|查询|显示|管理|更正|修改|纠正|停用|禁用|撤回|撤销|清除|删除|删掉|忘掉|忘记).*记忆"
)
_MEMORY = re.compile(
    r"记住|长期记忆|存入记忆|保存.*记忆|(?:别|不要|不准|禁止|不要再|不许|不用|勿)(?:再)?(?:记|保存|存储|留存|记录)"
)


def _external_denial(value: str) -> bool:
    return bool(_DEVICE.search(value) or (_DENY.search(value) and _EXPORT.search(value)))


def _forget_order(phrase: str) -> bool:
    # Chinese often omits the subject in "把伞忘了". Neither the verb alone
    # nor a negated, embedded "希望你" grants permission to seal prior chats.
    command = _FORGET_COMMAND.match(phrase)
    return bool(
        command
        and not _QUESTION.search(phrase)
        and (command["request"] or _FORGET_SCOPE.search(phrase))
    )


def restriction(text: str) -> Restriction | None:
    value = compact(text)
    raw = [compact(s) for s in split(text)]
    clauses = [clause_body(s) for s in raw]
    # Deny the entire submission, but do not infer authority to revoke history
    # by combining an unrelated date, a style instruction and an export noun.
    # Exclude memory-only clauses from history revocation, but never drop
    # an independent "忘了那次" or an explicit restriction on old chat.
    management = {s for s in clauses if _MANAGE.search(s)}
    history = [s for s in clauses if s not in management or re.search(r"对话|聊天|前文|历史", s)]
    controls = [_TOPIC.sub(";", s) for s in history if not STYLE.fullmatch(s)]
    # A report about one's own forgetfulness is not an imperative to revoke
    # other conversations. Keep ambiguous wording local, including on replay.
    commands = [
        _KEEP.sub(";", part)
        for original, clause in zip(raw, clauses, strict=True)
        if clause in history
        for part in re.split(r"[,!:]", original)
    ]
    if (
        _WITHDRAW.search(_KEEP.sub(";", ";".join(history) if management else value))
        or any(_forget_order(s) for s in commands)
        or any(_PAST.search(s) and _external_denial(s) for s in controls)
    ):
        return Restriction.HISTORY
    for clause in clauses:
        if _FORGET_LINK.search(clause):
            if _QUESTION.search(clause):
                return Restriction.CLARIFY
            return Restriction.REFERENCE
    if management:
        return Restriction.MANAGE
    # A request about who starts a topic is not a request to discard context.
    if _TOPIC.search(value):
        return Restriction.TOPIC
    if _KEEP.search(value):
        return Restriction.LOCAL
    if _MEMORY.search(value):
        return Restriction.MEMORY
    if _external_denial("".join(controls)):
        return Restriction.LOCAL
    # An unresolved negative used to disappear as a local "protected" part,
    # allowing the adjoining chat to become a standalone outbound question.
    if (
        _PRIVATE.search(value)
        or _FORGET_UNCLEAR.search(value)
        or any(_FORGET_COMMAND.match(s) for s in commands)
        or any(_UNCLEAR.match(s) and not STYLE.match(s) for s in clauses)
    ):
        return Restriction.CLARIFY
    return None


# The model has no write capability. A known assertion of an effect is never a
# receipt, even if a different clause in the same submission succeeded locally.
_EFFECT = re.compile(
    r"(?:已(?:经)?|我会|我帮你)(?:为你|替你|帮你|为您|帮您)?(?:设[好置]|登记|取消|转账|发送|按时提醒|安排好|替你提交)|"
    r"(?:已(?:经)?|我(?:会|将|帮你|为你|替你)?|帮你|替你)(?:为你|帮你|为您|替你|永久|牢牢|成功|彻底)*"
    r"(?:记住|记下|记在|记入|忘掉|忘记|忘了|遗忘|删除|删掉|清除|清空|抹去|移除|擦除|存入记忆|保存到记忆)|"
    r"(?:已(?:经)?|我会|我将)(?:把|将|从).{0,48}(?:忘掉|忘记|忘了|删除|删掉|清除|清空|抹去|擦除|移除|记住|存入|保存)|"
    r"(?:记住|忘掉|忘记|删除|删掉|清除|清空|抹去|遗忘)(?:了|成功|完成)|"
    r"(?:已(?:经)?|我会)(?:为你|帮你)?(?:更正|纠正|更新|修改|保存).{0,16}(?:记忆|记录|偏好)|"
    r"(?:以后|今后|我)(?:都)?(?:不会再|不再)(?:主动)?(?:提起?|说起|引用|聊|谈)|"
    r"(?:记忆|记录)(?:已经|已)(?:更新|保存|更正|修改|清理|移除|固定|停用|禁用)|"
    r"(?:已(?:经)?|我会|我将)(?:为你|帮你)?(?:固定|停用|禁止|禁用).{0,20}(?:记忆|问答引用|主动提|云端用途|云端使用)"
)


def claims_effect(text: str) -> bool:
    return _EFFECT.search(compact(text).replace("*", "").replace("\x60", "")) is not None
