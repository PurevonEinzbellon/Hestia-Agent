"""Local, whole-clause admission grammar. No model output enters this parser."""

import re
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from hestia_core.domain.reminder import Reminder, Schedule

NUM = r"(?:[0-9]{1,3}|[一二两三四五六七八九十]{1,3})"
AT = rf"(?:(?:今天|明天|后天)?(?:凌晨|早上|上午|中午|下午|晚上)?(?:{NUM}点(?:半|{NUM}分)?|[0-9]{{1,2}}[:：][0-9]{{2}})|{NUM}(?:分钟|小时)后)"
REFERENCE = {"", "它", "这个", "那个", "这件事", "这项", "刚才那事", "刚才那个", "这条", "刚才的"}
CONTROLS = {
    "cancel": r"取消|撤销",
    "stop": r"停催|不用再提醒我?|别再提醒我?|别再催|不要再提醒我?",
    "pause": r"暂停|先别做了|先暂停",
    "resume": r"恢复|继续提醒",
    "ack": r"知道了|已知悉",
    "read": r"已读|标为已读",
    "complete": r"已处理|已完成|办完了|已经完成了|已交了",
    "query": r"查看|查询|查一下|什么状态|怎么样了",
}
LABELS = {
    "memo": "已记下备忘",
    "alarm": "已登记提醒",
    "cancel": "已取消，已交接的提醒可能仍会出现",
    "stop": "已停催，未标为完成",
    "pause": "已暂停",
    "resume": "已恢复",
    "ack": "已知悉，不改变后续提醒",
    "read": "已读，不改变后续提醒",
    "complete": "已按你的反馈标为完成",
    "reschedule": "已改时",
    "query": "当前状态",
}


@dataclass(frozen=True)
class Proposal:
    kind: str
    text: str = ""
    task: Reminder | None = None
    schedule: Schedule | None = None
    once: bool = False


def number(s: str) -> int:
    if s.isascii():
        return int(s)
    s = s.replace("两", "二")
    if not re.fullmatch(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[一二三四五六七八九]", s):
        raise ValueError("bad_number")
    digits = "零一二三四五六七八九"
    if "十" in s:
        a, b = s.split("十")
        return digits.index(a or "一") * 10 + digits.index(b or "零")
    return digits.index(s)


def instant(s: str, anchor: int, zone: ZoneInfo, inherit: datetime | None = None) -> int:
    if relative := re.fullmatch(rf"({NUM})(分钟|小时)后", s):
        if inherit:
            raise ValueError("ambiguous_anchor")
        return anchor + number(relative[1]) * (60 if relative[2] == "分钟" else 3600)
    match = re.fullmatch(
        rf"(今天|明天|后天)?(凌晨|早上|上午|中午|下午|晚上)?({NUM})(?:点(半|{NUM}分)?|[:：]([0-9]{{2}}))",
        s,
    )
    if not match:
        raise ValueError("bad_time")
    day, period, hour, fraction, minute = match.groups()
    base = datetime.fromtimestamp(anchor, zone)
    if inherit and not day:
        base = inherit
    base += timedelta(days={"明天": 1, "后天": 2}.get(day, 0))
    h = number(hour)
    m = 30 if fraction == "半" else number((fraction or minute or "0").removesuffix("分"))
    if (
        period
        and h > 12
        or period in ("上午", "早上")
        and h == 12
        or period == "中午"
        and h not in (11, 12, 1, 2)
    ):
        raise ValueError("bad_hour")
    if period in ("下午", "晚上") or period == "中午" and h != 11:
        if not h or period == "晚上" and h == 12:
            raise ValueError("ambiguous_hour")
        h += 12 if h != 12 else 0
    elif period == "凌晨" and h == 12:
        h = 0
    elif not period and h < 12 and minute is None:
        if inherit and not day and inherit.hour >= 12:
            h += 12
        else:
            raise ValueError("missing_period")
    local = base.replace(hour=h, minute=m, second=0, microsecond=0, fold=0)
    if local.utcoffset() != local.replace(fold=1).utcoffset():
        raise ValueError("clock_transition")
    return int(local.timestamp())


def choose(
    name: str, tasks: list[Reminder], link: str | None, revision: int | None
) -> Reminder | None:
    name = name.removeprefix("把").strip()
    names = {name, name.removesuffix("提醒").removesuffix("的")}
    if names & REFERENCE:
        return next((t for t in tasks if t.target == link and t.revision == revision), None)
    matches = [t for t in tasks if t.title in names]
    if link:
        matches = [t for t in matches if t.target == link and t.revision == revision]
    return matches[0] if len(matches) == 1 else None


CONDITIONAL = re.compile(
    r"""如果|假如|假设|要是|除非|一起才|都成功|才做|否则|他说|她说|转述|有人说|[“”‘’「」"']"""
)
STYLE = re.compile(
    r"^(?:先别|别|不用|不要|不许|不需要)(?:开玩笑|分析|安慰|说教|庆祝|夸我|解释|用英文|调侃)"
)


def split(text: str) -> list[str]:
    # A condition or quote can govern several clauses. Never split inside one.
    if CONDITIONAL.search(text):
        return [text]
    return re.split(r"[；;。\n]|[，,]?\s*(?:另外|还有一件事|顺便|对了)[，,]?", text)


def clause_body(text: str) -> str:
    # Privacy checks and local task parsing must see the same imperative.
    return text.strip(" \t，,。！!").removeprefix("请").removeprefix("帮我").strip()


def propose(
    text: str,
    anchor: int,
    zone: ZoneInfo,
    tasks: list[Reminder],
    link: str | None,
    revision: int | None,
) -> Proposal:
    s = clause_body(text)
    if CONDITIONAL.search(s):
        return Proposal("protected", "这是条件或引语，没有改动委托。")
    if STYLE.match(s):
        return Proposal("chat", text)
    if re.search(
        r"^(?:不要|别|不用|不需要|先别)(?!再催|再提醒|做了|提醒|忘了提醒)|照旧|保持不变|不要取消|别取消|不取消",
        s,
    ):
        return Proposal("protected", "没有新增或修改委托。")
    if re.search(r"^(?:不要|别|不用|不需要)提醒", s):
        return Proposal("protected", "没有新增提醒。要停催，请明确指定已有委托。")
    if re.search(
        r"每天|每周|循环提醒|转账|付款|发给|发邮件|发消息|写入日历|帮我盯|跟踪进度|发布到", s
    ):
        return Proposal("unsupported", "未执行。这里只支持本机备忘、定时和截止提醒。")
    if re.fullmatch(r"(你能做什么|有哪些功能|你能干什么)[？?]?", s):
        return Proposal(
            "capability", "我能在这台 Mac 上管理备忘和提醒。未接手机、实时天气或外部代办。"
        )
    unclear = Proposal("clarify", "还没有改动。请引用具体委托，核对名称和最新版本。")
    time_gap = Proposal("clarify", "请补充事项和明确时刻（如明天下午三点），未登记。")
    if not s:
        return time_gap
    if re.search(r"^(?:拟委托|拟提醒)[：:]|叫我|喊我|到时叫|别忘了提醒|到点通知我", s):
        return Proposal("suggest", text)
    if re.search(r"^(?:先别|暂停)提醒", s) and not re.search(r"[？?]|吗$|是否|能不能|要不要", s):
        task = choose(
            re.sub(r"^(?:先别|暂停)提醒我?", "", s).removesuffix("了"), tasks, link, revision
        )
        return Proposal("pause", task=task) if task and task.schedule else unclear
    if re.search(r"[？?]|吗$|是否|能不能|要不要", s):
        if re.search(r"提醒|取消|暂停|恢复|改到|完成", s):
            return Proposal("clarify", "是在询问还是要更改委托？暂未操作。")
        return Proposal("chat", text)
    if memo := re.fullmatch(r"(?:记下|记个备忘|备忘|记一笔)[：: ]?(.+)", s):
        title = memo[1].strip()
        if not title or title in (":", "：") or re.search(r"提醒|取消|暂停|[，,]", title):
            return time_gap
        return Proposal("memo", title)
    s, once = re.subn(r"[，,]?(?:只提醒一次|只要一次|一次就好|只此一次)$", "", s)
    alarm = re.fullmatch(
        rf"(?:(?P<before>{AT})提醒我?|提醒我?(?P<after>{AT}))(?P<title>.+?)(?:[，,]?(?P<end>{AT})截止)?",
        s,
    )
    if alarm:
        title = alarm["title"].strip()
        if title in REFERENCE | {"我", "一下", "我一下", "吧"} or re.search(
            r"提醒|[，,]|截止|取消|改到|但|别|不要|不用|^再|除非|的话|的话才|或者|暂停|改为|才行|^[:：]|^半|^\d+分",
            title,
        ):
            return time_gap
        due = instant(alarm["before"] or alarm["after"], anchor, zone)
        deadline = (
            instant(alarm["end"], anchor, zone, datetime.fromtimestamp(due, zone))
            if alarm["end"]
            else None
        )
        return Proposal(
            "alarm",
            title,
            schedule=Schedule(zone.key, anchor, due, deadline),
            once=bool(once) or deadline is None,
        )
    if once:
        return time_gap
    if edit := re.fullmatch(rf"(.*?)(?:改到|改为|推迟到|提前到)({AT})", s):
        task = choose(edit[1], tasks, link, revision)
        if not task or not task.schedule or task.snooze or task.rank >= 0:
            return unclear
        due = instant(edit[2], anchor, zone)
        return Proposal(
            "reschedule",
            task=task,
            schedule=replace(task.schedule, anchor=anchor, zone=zone.key, due=due),
        )
    for kind, verbs in CONTROLS.items():
        if match := re.fullmatch(rf"(?:({verbs})(.*)|(.*?)({verbs}))", s):
            task = choose(match[2] or match[3] or "", tasks, link, revision)
            if not task or (not task.schedule and kind in ("pause", "stop", "resume")):
                return unclear
            return Proposal(kind, task=task)
    if re.search(
        "提醒|备忘|记下|截止|改到|改为|[先暂]停|别做|取消|撤销|恢复|改期|处理了|别催|改时间", s
    ):
        return time_gap
    return Proposal("chat", text)


def review_draft(source: str, draft: str, anchor: int, zone: str) -> bool:
    # Strictly a read-only preview: only a complete, single alarm with grounded
    # title and unchanged time expression may be shown for manual resubmission.
    if len(draft) > 240 or not draft.isprintable() or split(draft) != [draft]:
        return False
    try:
        item = propose(draft, anchor, ZoneInfo(zone), [], None, None)
    except ValueError, OverflowError:
        return False
    times = re.findall(AT, source)
    return (
        item.kind == "alarm"
        and item.text in source
        and len(times) == 1
        and times == re.findall(AT, draft)
        and not re.search("截止|否|不|取消|先别|暂停|改到|或者|再提醒|[？?]", source)
    )
