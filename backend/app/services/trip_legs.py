"""往返分程辅助：判断往返、各程剩余需求、已付款进度与已订行程日期。

约定：
- 单程/非机票委托沿用旧语义：``order.quantity`` 就是剩余需求，``leg_progress`` 为空；
- 往返委托 ``order.quantity`` 表示「每一程」需要的张数，各程已付款张数记录在
  ``order.leg_progress``（如 ``{"out": 1}``），所有程都达到 quantity 才算整单成交；
- 程标识：去程 ``out``、回程 ``back``；单程为 ``None``。
"""

from __future__ import annotations

from datetime import date as date_cls


def is_round_trip(order) -> bool:
    cond = getattr(order, "conditions", None) or {}
    return str(cond.get("round_trip") or "") == "1" and bool(cond.get("back_date"))


def trip_legs(order) -> list[str]:
    """委托包含的程列表；非往返返回空列表。"""
    if not is_round_trip(order):
        return []
    cond = order.conditions or {}
    legs: list[str] = []
    if cond.get("date"):
        legs.append("out")
    if cond.get("back_date"):
        legs.append("back")
    return legs


def leg_for_event(order, event_payload: dict | None = None) -> str | None:
    """给定事件判断属于哪一程；单程返回 None。"""
    if not is_round_trip(order):
        return None
    payload = event_payload or {}
    leg = payload.get("leg")
    if leg in ("out", "back"):
        return str(leg)
    cond = order.conditions or {}
    if str(payload.get("date") or "") == str(cond.get("back_date") or ""):
        return "back"
    return "out"


def leg_progress(order) -> dict[str, int]:
    raw = getattr(order, "leg_progress", None) or {}
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for key in ("out", "back"):
        try:
            result[key] = max(0, int(raw.get(key) or 0))
        except (TypeError, ValueError):
            result[key] = 0
    return result


def leg_remaining(order, leg: str | None = None) -> int:
    """该程还需要买几张。"""
    if not is_round_trip(order):
        return max(0, int(order.quantity or 0))
    if leg is None:
        leg = "out"
    progress = leg_progress(order)
    return max(0, int(order.quantity or 0) - int(progress.get(str(leg), 0)))


def paid_legs(order) -> list[str]:
    """往返单里已经付过款的程；单程在 EXECUTED 时返回 [None]。"""
    from app.enums import OrderStatus

    if not is_round_trip(order):
        return [None] if order.status is OrderStatus.EXECUTED else []
    progress = leg_progress(order)
    return [leg for leg in trip_legs(order) if progress.get(leg, 0) > 0]


def all_legs_fulfilled(order) -> bool:
    if not is_round_trip(order):
        return int(order.quantity or 0) <= 0
    legs = trip_legs(order)
    if not legs:
        return False
    progress = leg_progress(order)
    return all(progress.get(leg, 0) >= int(order.quantity or 0) for leg in legs)


def add_leg_payment(order, leg: str | None, quantity: int) -> dict[str, int]:
    """把本次付款张数计入对应程，返回新的 leg_progress（JSON 列需整体赋值才可被追踪）。"""
    progress = leg_progress(order)
    key = str(leg or "out")
    progress[key] = progress.get(key, 0) + max(0, int(quantity or 0))
    order.leg_progress = progress
    return progress


def booked_trip_date_passed(order, today_local: date_cls) -> bool:
    """所有可能的出行日期都已过去 → 委托可自动到期。"""
    cond = order.conditions or {}
    dates: list[str] = []
    for key in ("date", "back_date"):
        if cond.get(key):
            dates.append(str(cond[key]))
    if not dates and cond.get("date_start") and cond.get("date_end"):
        dates.append(str(cond["date_end"]))
    if not dates:
        return False
    parsed: list[date_cls] = []
    for raw in dates:
        try:
            parsed.append(date_cls.fromisoformat(raw[:10]))
        except ValueError:
            continue
    if not parsed:
        return False
    return all(d < today_local for d in parsed)
