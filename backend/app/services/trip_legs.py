"""行程分程辅助：单程 / 往返（含灵活日期窗口）/ 多程·缺口程 / 各程剩余需求与预算。

约定：
- 单程/非机票：``order.quantity`` 与 ``order.budget_max`` 直接生效，``leg_progress`` 为空；
- 往返：``leg_progress`` 记录各程已付款张数（键 ``out``/``back``），每程日期可单日或窗口；
- 多程/缺口程：``conditions["legs"]`` 为列表，每项 ``{id, route, date|date_start/date_end,
  budget_max?, quantity?}``；每程预算/数量可覆盖订单级默认值，进度同样记在 ``leg_progress``；
- 所有程都付满各自数量才算整单成交。
"""

from __future__ import annotations

import json
from datetime import date as date_cls
from datetime import timedelta

MAX_WINDOW_DAYS = 14


def _parse_date(raw) -> date_cls | None:
    text = str(raw or "").strip()[:10]
    if not text:
        return None
    try:
        return date_cls.fromisoformat(text)
    except ValueError:
        return None


def _window_dates(date_value=None, start=None, end=None) -> list[str]:
    """单日或窗口 → ISO 日期列表（窗口最长截断 14 天）。"""
    if date_value:
        return [str(date_value)[:10]]
    d1, d2 = _parse_date(start), _parse_date(end)
    if d1 is None or d2 is None or d2 < d1:
        return []
    days = min((d2 - d1).days + 1, MAX_WINDOW_DAYS)
    return [(d1 + timedelta(days=i)).isoformat() for i in range(days)]


def raw_multi_legs(order) -> list[dict]:
    cond = getattr(order, "conditions", None) or {}
    raw = cond.get("legs")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (ValueError, TypeError):
            raw = None
    if not isinstance(raw, list):
        return []
    legs: list[dict] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        route = str(item.get("route") or "").strip()
        if not route:
            continue
        leg = dict(item)
        leg["id"] = str(item.get("id") or f"leg{index + 1}")
        leg["route"] = route
        legs.append(leg)
    return legs


def is_multi_leg(order) -> bool:
    return len(raw_multi_legs(order)) >= 2


def is_round_trip(order) -> bool:
    cond = getattr(order, "conditions", None) or {}
    if is_multi_leg(order):
        return False
    if str(cond.get("round_trip") or "") != "1":
        return False
    has_back = bool(
        cond.get("back_date") or cond.get("back_date_start") or cond.get("back_date_end")
    )
    return has_back


def uses_leg_progress(order) -> bool:
    return is_round_trip(order) or is_multi_leg(order)


def leg_definitions(order) -> list[dict]:
    """逐程定义（多程 / 往返）；单程返回空列表。

    每个定义：{id, route, dates, labels, budget_max, quantity, date, date_start, date_end,
    label, is_window}
    """
    cond = getattr(order, "conditions", None) or {}
    multi = raw_multi_legs(order)
    if len(multi) >= 2:
        defs: list[dict] = []
        for index, leg in enumerate(multi):
            dates = _window_dates(
                leg.get("date"), leg.get("date_start"), leg.get("date_end")
            )
            defs.append(
                {
                    "id": leg["id"],
                    "route": leg["route"],
                    "dates": dates,
                    "label": f"第{index + 1}程",
                    "date": leg.get("date"),
                    "date_start": leg.get("date_start"),
                    "date_end": leg.get("date_end"),
                    "is_window": not bool(leg.get("date")),
                    "budget_max": leg.get("budget_max"),
                    "quantity": leg.get("quantity"),
                }
            )
        return defs
    if not is_round_trip(order):
        return []
    out_dates = _window_dates(
        cond.get("date"), cond.get("date_start"), cond.get("date_end")
    )
    back_dates = _window_dates(
        cond.get("back_date"), cond.get("back_date_start"), cond.get("back_date_end")
    )
    defs = []
    if out_dates:
        defs.append(
            {
                "id": "out",
                "route": str(cond.get("route") or ""),
                "dates": out_dates,
                "label": "去程",
                "date": cond.get("date"),
                "date_start": cond.get("date_start"),
                "date_end": cond.get("date_end"),
                "is_window": not bool(cond.get("date")),
                "budget_max": None,
                "quantity": None,
            }
        )
    if back_dates:
        defs.append(
            {
                "id": "back",
                "route": str(cond.get("back_route") or ""),
                "dates": back_dates,
                "label": "回程",
                "date": cond.get("back_date"),
                "date_start": cond.get("back_date_start"),
                "date_end": cond.get("back_date_end"),
                "is_window": not bool(cond.get("back_date")),
                "budget_max": None,
                "quantity": None,
            }
        )
    return defs


def leg_definition(order, leg_id: str | None) -> dict | None:
    for item in leg_definitions(order):
        if item["id"] == leg_id:
            return item
    return None


def trip_legs(order) -> list[str]:
    """委托包含的程 ID 列表（多程或往返）；单程返回空列表。"""
    return [item["id"] for item in leg_definitions(order)]


def leg_for_event(order, event_payload: dict | None = None) -> str | None:
    """给定事件判断属于哪一程；单程返回 None。"""
    if not uses_leg_progress(order):
        return None
    payload = event_payload or {}
    leg_id = str(payload.get("leg") or "")
    ids = set(trip_legs(order))
    if leg_id and leg_id in ids:
        return leg_id
    if is_round_trip(order):
        cond = order.conditions or {}
        if leg_id in ("out", "back"):
            return leg_id
        if str(payload.get("date") or "") in {
            str(cond.get("back_date") or ""),
            str(cond.get("back_date_start") or ""),
            str(cond.get("back_date_end") or ""),
        }:
            return "back"
        return "out"
    # 多程：按航线 + 日期归属匹配
    payload_route = str(payload.get("route") or "")
    payload_date = str(payload.get("date") or "")[:10]
    for item in leg_definitions(order):
        if payload_route and item["route"] != payload_route:
            continue
        if payload_date and item.get("dates") and payload_date not in item["dates"]:
            continue
        return item["id"]
    return trip_legs(order)[0] if trip_legs(order) else None


def leg_label(order, leg: str | None) -> str:
    if leg is None:
        return ""
    item = leg_definition(order, str(leg))
    return str(item["label"]) if item else ""


def leg_progress(order) -> dict[str, int]:
    raw = getattr(order, "leg_progress", None) or {}
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for key, value in raw.items():
        try:
            result[str(key)] = max(0, int(value or 0))
        except (TypeError, ValueError):
            result[str(key)] = 0
    return result


def leg_quantity(order, leg: str | None = None) -> int:
    if is_multi_leg(order) and leg is not None:
        item = leg_definition(order, leg)
        if item is not None:
            try:
                qty = int(item.get("quantity") or 0)
            except (TypeError, ValueError):
                qty = 0
            if qty > 0:
                return qty
    return max(0, int(getattr(order, "quantity", 0) or 0))


def leg_budget(order, leg: str | None = None) -> int | None:
    if is_multi_leg(order) and leg is not None:
        item = leg_definition(order, leg)
        if item is not None and item.get("budget_max") not in (None, ""):
            try:
                value = int(item["budget_max"])
                if value > 0:
                    return value
            except (TypeError, ValueError):
                pass
    budget = getattr(order, "budget_max", None)
    return int(budget) if budget is not None else None


def leg_remaining(order, leg: str | None = None) -> int:
    """该程还需要买几张。"""
    if not uses_leg_progress(order):
        return max(0, int(getattr(order, "quantity", 0) or 0))
    if leg is None:
        ids = trip_legs(order)
        leg = ids[0] if ids else "out"
    progress = leg_progress(order)
    return max(0, leg_quantity(order, str(leg)) - int(progress.get(str(leg), 0)))


def paid_legs(order) -> list[str]:
    """已付过款的程；单程在 EXECUTED 时返回 [None]。"""
    from app.enums import OrderStatus

    if not uses_leg_progress(order):
        return [None] if order.status is OrderStatus.EXECUTED else []
    progress = leg_progress(order)
    return [leg for leg in trip_legs(order) if progress.get(leg, 0) > 0]


def all_legs_fulfilled(order) -> bool:
    if not uses_leg_progress(order):
        return int(getattr(order, "quantity", 0) or 0) <= 0
    ids = trip_legs(order)
    if not ids:
        return False
    return all(leg_remaining(order, leg_id) <= 0 for leg_id in ids)


def add_leg_payment(order, leg: str | None, quantity: int) -> dict[str, int]:
    """把本次付款张数计入对应程，返回新的 leg_progress（JSON 列需整体赋值才可被追踪）。"""
    progress = leg_progress(order)
    for item in trip_legs(order):
        progress.setdefault(item, 0)
    key = str(leg or (trip_legs(order)[0] if trip_legs(order) else "out"))
    progress[key] = progress.get(key, 0) + max(0, int(quantity or 0))
    order.leg_progress = progress
    return progress


def all_trip_dates(order) -> list[str]:
    """委托所有可能的出行日期（多程/往返窗口取全部日期并集）。"""
    cond = getattr(order, "conditions", None) or {}
    dates: list[str] = []
    defs = leg_definitions(order)
    if defs:
        for item in defs:
            for day in item.get("dates") or []:
                if day not in dates:
                    dates.append(day)
        return dates
    for key in ("date", "back_date"):
        if cond.get(key):
            dates.append(str(cond[key])[:10])
    if cond.get("date_start") or cond.get("date_end"):
        for day in _window_dates(None, cond.get("date_start"), cond.get("date_end")):
            if day not in dates:
                dates.append(day)
    if cond.get("back_date_start") or cond.get("back_date_end"):
        for day in _window_dates(None, cond.get("back_date_start"), cond.get("back_date_end")):
            if day not in dates:
                dates.append(day)
    return dates


PASSENGER_KEYS = ("adults", "children", "infants")


def passenger_mix_present(order) -> bool:
    cond = getattr(order, "conditions", None) or {}
    return any(key in cond for key in PASSENGER_KEYS) or cond.get("budget_scope") == "total"


def passenger_counts(order) -> tuple[int, int, int]:
    """返回 (成人, 儿童, 婴儿)；缺省为 (1, 0, 0)。"""
    cond = getattr(order, "conditions", None) or {}
    try:
        adults = max(1, int(str(cond.get("adults") or 1)))
    except (TypeError, ValueError):
        adults = 1
    try:
        children = max(0, int(str(cond.get("children") or 0)))
    except (TypeError, ValueError):
        children = 0
    try:
        infants = max(0, int(str(cond.get("infants") or 0)))
    except (TypeError, ValueError):
        infants = 0
    return adults, children, infants


def passenger_seats(order) -> int:
    adults, children, _infants = passenger_counts(order)
    return max(1, adults + children)


def passenger_counts_from_conditions(conditions: dict | None) -> tuple[int, int, int] | None:
    """条件里是否显式包含乘客构成；没有则返回 None（兼容旧的全成人按张数量模式）。"""
    cond = conditions or {}
    if not any(key in cond for key in PASSENGER_KEYS):
        return None
    try:
        adults = max(1, int(str(cond.get("adults") or 1)))
        children = max(0, int(str(cond.get("children") or 0)))
        infants = max(0, int(str(cond.get("infants") or 0)))
    except (TypeError, ValueError):
        return None
    return adults, children, infants


def passenger_seats_from_conditions(conditions: dict | None) -> int | None:
    counts = passenger_counts_from_conditions(conditions)
    if counts is None:
        return None
    return max(1, counts[0] + counts[1])


def budget_scope(order) -> str:
    cond = getattr(order, "conditions", None) or {}
    scope = str(cond.get("budget_scope") or "").strip()
    if scope in ("total", "per_ticket"):
        return scope
    return "total" if passenger_counts_from_conditions(cond) else "per_ticket"


def booked_trip_date_passed(order, today_local: date_cls) -> bool:
    """所有可能的出行日期都已过去 → 委托可自动到期。"""
    dates = []
    for raw in all_trip_dates(order):
        parsed = _parse_date(raw)
        if parsed is not None:
            dates.append(parsed)
    if not dates:
        return False
    return all(d < today_local for d in dates)
