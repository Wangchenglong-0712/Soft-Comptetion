"""航班偏好过滤与起飞判断（纯函数，供真实巡检与未命中诊断共用）。

从 real_flight.py 抽出的低耦合规则层：输入航班字典 + 委托程条件，输出不满足原因码或 None。
"""

from __future__ import annotations

from datetime import datetime

from app.services.clock import shanghai_now
from app.services.fare_rules import infer_fare_tier
from app.services.price_history import airline_matches

TIME_WINDOWS: dict[str, tuple[int, int]] = {
    "早": (5, 12),
    "午": (12, 16),
    "晚": (16, 24),
    "红眼": (0, 5),
}
CABIN_CN: dict[str, str] = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}


def _to_int(value) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _to_minutes(value) -> int | None:
    text = str(value or "").strip()[:5]
    if ":" not in text:
        return None
    try:
        hour, minute = (int(x) for x in text.split(":"))
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


def is_departed(flight: dict, now_local: datetime | None = None) -> bool:
    """航班是否已起飞（或日期已过去）：已起飞的航班不能再推荐给用户。"""
    raw_date = str(flight.get("date") or "")[:10]
    if not raw_date:
        return False
    local_now = now_local or shanghai_now()
    today_iso = local_now.date().isoformat()
    if raw_date < today_iso:
        return True
    if raw_date > today_iso:
        return False
    raw_time = str(flight.get("depart_time") or "")[:5]
    try:
        dep_hour, dep_min = (int(x) for x in raw_time.split(":"))
    except (ValueError, TypeError):
        return False
    return (dep_hour, dep_min) <= (local_now.hour, local_now.minute)


def ineligible_reason(
    flight: dict, leg: dict, now_local: datetime | None = None
) -> str | None:
    """返回不满足偏好的原因码；None 表示通过全部筛选（供诊断漏斗统计）。"""
    if not flight.get("flight_no") or flight.get("seats", 0) <= 0:
        return "sold_out_or_invalid"
    if is_departed(flight, now_local):
        return "departed"
    if leg["direct_only"] and flight.get("journey_type") != "直达":
        return "not_direct"
    if leg["flight_nos"] and flight["flight_no"].upper() not in leg["flight_nos"]:
        return "flight_no_mismatch"
    cabin_cn = CABIN_CN.get(str(leg["cabin"] or ""))
    if cabin_cn and cabin_cn not in str(flight.get("cabin_class") or ""):
        return "cabin_mismatch"
    airline = str(leg["airline"] or "")
    if airline:
        fa = str(flight.get("airline") or "")
        if not airline_matches(airline, fa):
            return "airline_mismatch"
    max_duration_hours = _to_int(leg.get("max_duration_hours"))
    if max_duration_hours:
        duration_min = _to_int(flight.get("duration_min")) or 0
        if duration_min > 0 and duration_min > max_duration_hours * 60:
            return "duration_exceeded"
    arrive_before = leg.get("arrive_before")
    if arrive_before:
        deadline = _to_minutes(arrive_before)
        dep = _to_minutes(str(flight.get("depart_time") or "")[:5])
        arr = _to_minutes(str(flight.get("arr_time") or "")[:5])
        duration_min = _to_int(flight.get("duration_min")) or 0
        if deadline is not None and dep is not None:
            if duration_min > 0:
                arrival_total = dep + duration_min
            elif arr is not None:
                arrival_total = arr + (1440 if arr < dep else 0)
            else:
                arrival_total = None
            if arrival_total is not None and arrival_total > deadline:
                return "arrive_too_late"
    min_baggage = _to_int(leg.get("min_checked_baggage_kg"))
    if min_baggage and min_baggage > 0:
        actual_baggage = _to_int(flight.get("baggage_kg"))
        if actual_baggage is None or actual_baggage < min_baggage:
            return "baggage_insufficient"
    for flag in ("refundable", "changeable"):
        preference = str(leg.get(flag) or "").strip().lower()
        if preference in ("true", "false"):
            actual = flight.get(flag)
            if actual is None or bool(actual) != (preference == "true"):
                return f"{flag}_mismatch"
    wanted_tier = str(leg.get("fare_tier") or "").strip().lower()
    if wanted_tier:
        if infer_fare_tier(flight) != wanted_tier:
            return "fare_tier_mismatch"
    pref = leg["time_pref"]
    if pref:
        lo, hi = TIME_WINDOWS.get(pref, (0, 24))
        try:
            hour = int(str(flight.get("depart_time") or "")[:2])
        except ValueError:
            return "time_pref_mismatch"
        if not (lo <= hour < hi):
            return "time_pref_mismatch"
    return None


__all__ = ["CABIN_CN", "TIME_WINDOWS", "ineligible_reason", "is_departed"]
