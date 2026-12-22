"""core/timefmt.py — 本地时间格式化与时间窗解析（按需时间查询 + 检索时间过滤）。

背景：模型自身没有时钟。2026-11-13 起宿主不再把时间标签注入消息（模型输入保持干净），
改由 get_current_time 工具按需给出当前时间。本模块承载：

- now_fields()/now_text()：当前本地时间的结构化字段与可读文本（工具结果用）；
- now_line()/stamp()：纯文本形态，供工具结果文案使用；
- local_text()：工具检索结果里的本地可读时间；
- parse_local_bound()：把模型给出的本地时间（YYYY-MM-DD 或 YYYY-MM-DD HH:MM）
  转成 UTC ISO 边界，供 messages.created_at 范围过滤。

messages.created_at 一律由 datetime.now(timezone.utc).isoformat() 写入
（memory/store.py），即库内为 UTC；凡给模型看的时间一律 astimezone() 转本地
时区，否则傍晚提问会出现差一天的判断错误。
"""

import datetime as _dt
import re

_WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

_LOCAL_RE = re.compile(
    r"^(\d{4})-(\d{1,2})-(\d{1,2})(?:[ T](\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?$"
)


def to_local(value) -> _dt.datetime | None:
    """UTC ISO 字符串（或 datetime）→ 本地 aware datetime；空/非法 → None。"""
    if value is None:
        return None
    dt = value
    if isinstance(dt, str):
        s = dt.strip()
        if not s:
            return None
        try:
            dt = _dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(dt, _dt.datetime):
        return None
    try:
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=_dt.timezone.utc)
        return dt.astimezone()
    except (ValueError, OSError):
        return None


def offset_label(dt: _dt.datetime) -> str:
    """本地时区偏移标签（如 UTC+08:00）——本地时区名在 Windows 上为中文长名，故用偏移。"""
    off = dt.utcoffset() or _dt.timedelta(0)
    total = int(off.total_seconds())
    sign = "+" if total >= 0 else "-"
    total = abs(total)
    return f"UTC{sign}{total // 3600:02d}:{total % 3600 // 60:02d}"


def now_line() -> str:
    """当前时间纯文本形态（工具文案用，如 [当前时间 2026-08-26 21:30:05 周三 UTC+08:00]）。"""
    return f"[当前时间 {now_text()}]"


def now_fields() -> dict:
    """当前本地时间结构化字段（date/time/weekday/utc_offset/text）。"""
    dt = _dt.datetime.now().astimezone()
    date = dt.strftime("%Y-%m-%d")
    clock = dt.strftime("%H:%M:%S")
    weekday = _WEEKDAYS[dt.weekday()]
    offset = offset_label(dt)
    return {
        "date": date,
        "time": clock,
        "weekday": weekday,
        "utc_offset": offset,
        "text": f"{date} {clock} {weekday} {offset}",
    }


def now_text() -> str:
    """当前本地时间正文（日期 + 星期 + 时区偏移）。"""
    return now_fields()["text"]


def stamp(created_at, with_weekday: bool = False) -> str:
    """消息本地时间戳方括号形态（如 [2026-08-26 21:30]）；空/非法 → 空串。"""
    dt = to_local(created_at)
    if dt is None:
        return ""
    text = dt.strftime("%Y-%m-%d %H:%M")
    if with_weekday:
        text = f"{text} {_WEEKDAYS[dt.weekday()]}"
    return f"[{text}]"


def local_text(created_at, with_weekday: bool = False) -> str:
    """检索结果里的本地可读时间（如 2026-08-26 21:30 周三）；空/非法 → 空串。"""
    return stamp(created_at, with_weekday=with_weekday).strip("[]")


def parse_local_bound(value, is_end: bool = False) -> tuple[str, str] | None:
    """本地时间参数 → (UTC ISO 边界, 本地可读文本)；无法解析返回 None。

    只给日期时：起点补当日 00:00:00，终点补当日 23:59:59（is_end=True），
    使「since=2026-08-25 & until=2026-08-25」等价于「整日」。
    """
    s = str(value or "").strip()
    if not s:
        return None
    m = _LOCAL_RE.match(s)
    if not m:
        return None
    year, month, day, hh, mi, ss = m.groups()
    if hh is None:
        hour, minute, second = (23, 59, 59) if is_end else (0, 0, 0)
    else:
        hour, minute, second = int(hh), int(mi), int(ss or 0)
    try:
        local = _dt.datetime(int(year), int(month), int(day), hour, minute, second).astimezone()
    except (ValueError, OSError):
        return None
    return (
        local.astimezone(_dt.timezone.utc).isoformat(),
        local.strftime("%Y-%m-%d %H:%M:%S"),
    )
