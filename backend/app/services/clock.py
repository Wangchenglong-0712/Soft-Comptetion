"""时间与时区工具：库内统一 naive UTC，用户侧统一 Asia/Shanghai。

与 models.base.now_utc 语义一致（ORM 列默认直接用那份，此处为引擎/服务层提供同一约定）。
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")

# date.weekday() 0-6（周一到周日）→ 中文星期
WEEKDAY_CN = "一二三四五六日"


def now_utc() -> datetime:
    """当前 naive UTC（库内时间标准）。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def shanghai_now() -> datetime:
    """当前 Asia/Shanghai 本地 naive 时间（用户视角）。"""
    return datetime.now(SHANGHAI).replace(tzinfo=None)


def local_to_utc(local_naive: datetime) -> datetime:
    """Asia/Shanghai 本地 naive → UTC naive。"""
    return local_naive.replace(tzinfo=SHANGHAI).astimezone(timezone.utc).replace(tzinfo=None)


def utc_to_local(utc_naive: datetime) -> datetime:
    """UTC naive → Asia/Shanghai 本地 naive。"""
    return utc_naive.replace(tzinfo=timezone.utc).astimezone(SHANGHAI).replace(tzinfo=None)


def end_of_day(d: date) -> datetime:
    """某天的 23:59:59（本地）。"""
    return datetime.combine(d, time(23, 59, 59))


def next_weekday(weekday: int, from_date: date | None = None) -> date:
    """下一个周 weekday（0=周一…6=周日）；今天即是则返回今天。"""
    base = from_date or shanghai_now().date()
    days_ahead = (weekday - base.weekday()) % 7
    return base + timedelta(days=days_ahead)


def weekday_char(d: date) -> str:
    """date → 中文星期字符（用于提示词）。"""
    return WEEKDAY_CN[d.weekday()]


def next_annual_date(month: int, day: int, from_date: date | None = None) -> date:
    """最近一个尚未过去的月日（当天算今年；与自然语言解析器的年份规则一致）。"""
    base = from_date or shanghai_now().date()
    year = base.year if (month, day) >= (base.month, base.day) else base.year + 1
    return date(year, month, day)
