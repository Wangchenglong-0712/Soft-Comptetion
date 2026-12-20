"""时区时钟工具测试。"""

from datetime import date, datetime

from app.services.clock import (
    end_of_day,
    local_to_utc,
    next_weekday,
    shanghai_now,
    utc_to_local,
    weekday_char,
)


def test_utc_shanghai_roundtrip():
    # UTC 0:30 == 上海 8:30（Asia/Shanghai 无夏令时，固定 +8）
    assert utc_to_local(datetime(2026, 12, 20, 0, 30)) == datetime(2026, 12, 20, 8, 30)
    assert local_to_utc(datetime(2026, 12, 20, 8, 30)) == datetime(2026, 12, 20, 0, 30)


def test_next_weekday_from_sunday():
    sunday = date(2026, 12, 20)
    assert next_weekday(5, sunday) == date(2026, 12, 26)  # 周六
    assert next_weekday(4, sunday) == date(2026, 12, 25)  # 周五


def test_next_weekday_today_counts():
    # 今天即周日（weekday=6）：应返回今天而不是下周
    assert next_weekday(6, date(2026, 12, 20)) == date(2026, 12, 20)


def test_end_of_day_and_weekday_char():
    assert end_of_day(date(2026, 12, 26)) == datetime(2026, 12, 26, 23, 59, 59)
    assert weekday_char(date(2026, 12, 20)) == "日"
    assert weekday_char(date(2026, 12, 21)) == "一"


def test_shanghai_now_is_naive_local():
    now = shanghai_now()
    assert now.tzinfo is None
    assert now.year >= 2026
