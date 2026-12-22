"""已订行程提取：把「已确认决策卡/已付款程」还原成可加日历、可提醒的真实行程。

- 单程：仅 EXECUTED 后返回已确认卡片对应的行程（按实际事件日期/起飞时刻）；
- 往返：按 ``leg_progress`` 只返回已经付款的程（去程已付、回程还在蹲时不生成回程行程）；
- 兼容旧数据：真实日期缺失时回退委托条件里的 date/back_date。
"""

from __future__ import annotations

from app.enums import CardStatus, OrderCategory, OrderStatus
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.trip_legs import is_round_trip, leg_for_event, paid_legs, trip_legs


def collect_bookings(session, order: DelegationOrder) -> list[dict]:
    """返回已订行程列表（按日期排序）。"""
    if order.category is not OrderCategory.FLIGHT:
        return []
    cond = order.conditions or {}
    round_trip = is_round_trip(order)
    if round_trip:
        paid = set(paid_legs(order))
        if not paid:
            return []
    else:
        if order.status is not OrderStatus.EXECUTED:
            return []
        paid = set()

    cards = session.scalars(
        select_confirmed_cards(order.id)
    ).all()
    bookings: dict[tuple, dict] = {}
    for card in cards:
        event = session.get(MonitorEvent, card.event_id)
        payload = (event.payload or {}) if event is not None else {}
        leg = None
        if round_trip:
            leg = leg_for_event(order, payload)
            if leg not in paid:
                continue
        elif not leg_for_event(order, payload):
            leg = None
        date_value = str(payload.get("date") or cond.get("date") or "")
        if not date_value and leg == "back":
            date_value = str(cond.get("back_date") or "")
        if not date_value:
            continue
        route = str(payload.get("route") or "")
        if not route:
            route = str(cond.get("back_route") if leg == "back" else cond.get("route") or "")
        flight_no = str(payload.get("flight_no") or "")
        key = (leg or "", date_value, flight_no)
        bookings[key] = {
            "card_id": card.id,
            "leg": leg,
            "label": ("去程" if leg == "out" else "回程") if round_trip else "",
            "date": date_value[:10],
            "depart_time": str(payload.get("depart_time") or ""),
            "flight_no": flight_no,
            "airline": str(payload.get("airline") or ""),
            "route": route,
            "duration_min": int(payload.get("duration_min") or 0),
            "price": card.price,
            "quantity": card.quantity,
        }
    return sorted(bookings.values(), key=lambda b: (b["date"], b["leg"] or "", b["card_id"]))


def select_confirmed_cards(order_id: int):
    from sqlalchemy import select

    return (
        select(DecisionCard)
        .where(DecisionCard.order_id == order_id, DecisionCard.status == CardStatus.CONFIRMED)
        .order_by(DecisionCard.id.asc())
    )


def order_has_booked_trip(order: DelegationOrder) -> bool:
    """是否已有可提醒/可导出的已订行程（往返部分付款也算）。"""
    if order.category is not OrderCategory.FLIGHT:
        return False
    if order.status is OrderStatus.EXECUTED:
        return True
    return is_round_trip(order) and bool(paid_legs(order))


def fallback_trip_dates(order: DelegationOrder) -> list[dict]:
    """无已确认卡片时的兼容日期（往返且未记录进度时两程都返回）。"""
    cond = order.conditions or {}
    trips: list[dict] = []
    if is_round_trip(order):
        for leg in trip_legs(order):
            date_value = cond.get("date") if leg == "out" else cond.get("back_date")
            if date_value:
                trips.append(
                    {
                        "date": str(date_value)[:10],
                        "label": "去程" if leg == "out" else "回程",
                    }
                )
    elif cond.get("date"):
        trips.append({"date": str(cond["date"])[:10], "label": ""})
    elif cond.get("date_start") and cond.get("date_end"):
        trips.append({"date": str(cond["date_start"])[:10], "label": ""})
    return trips
