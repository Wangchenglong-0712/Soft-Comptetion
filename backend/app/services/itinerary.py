"""已订行程提取：把「已确认决策卡/已付款程」还原成可加日历、可提醒的真实行程。

- 单程：仅 EXECUTED 后返回已确认卡片对应的行程（按实际事件日期/起飞时刻）；
- 往返：按 ``leg_progress`` 只返回已经付款的程（去程已付、回程还在蹲时不生成回程行程）；
- 兼容旧数据：真实日期缺失时回退委托条件里的 date/back_date。
"""

from __future__ import annotations

from app.enums import CardStatus, OrderCategory, OrderStatus
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.trip_legs import (
    leg_definition,
    leg_for_event,
    leg_label,
    paid_legs,
    trip_legs,
    uses_leg_progress,
)


def collect_bookings(session, order: DelegationOrder) -> list[dict]:
    """返回已订行程列表（按日期排序）。"""
    if order.category is not OrderCategory.FLIGHT:
        return []
    cond = order.conditions or {}
    leg_mode = uses_leg_progress(order)
    if leg_mode:
        paid = set(paid_legs(order))
        if not paid:
            return []
    else:
        if order.status is not OrderStatus.EXECUTED:
            return []
        paid = set()

    cards = session.scalars(select_confirmed_cards(order.id)).all()
    bookings: dict[tuple, dict] = {}
    for card in cards:
        event = session.get(MonitorEvent, card.event_id)
        payload = (event.payload or {}) if event is not None else {}
        leg = None
        if leg_mode:
            leg = leg_for_event(order, payload)
            if leg not in paid:
                continue
        definition = leg_definition(order, leg) if leg_mode else None
        date_value = str(
            payload.get("date")
            or cond.get("date")
            or (definition or {}).get("date")
            or ""
        )
        if not date_value and leg_mode and definition:
            dates = definition.get("dates") or []
            date_value = dates[0] if dates else ""
        if not date_value:
            continue
        route = str(payload.get("route") or "")
        if not route:
            route = str(
                (definition or {}).get("route")
                or (cond.get("back_route") if leg == "back" else cond.get("route"))
                or ""
            )
        flight_no = str(payload.get("flight_no") or "")
        key = (leg or "", date_value, flight_no)
        bookings[key] = {
            "card_id": card.id,
            "leg": leg,
            "label": leg_label(order, leg) if leg_mode else "",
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
    """是否已有可提醒/可导出的已订行程（往返/多程部分付款也算）。"""
    if order.category is not OrderCategory.FLIGHT:
        return False
    if order.status is OrderStatus.EXECUTED:
        return True
    return uses_leg_progress(order) and bool(paid_legs(order))


def fallback_trip_dates(order: DelegationOrder) -> list[dict]:
    """无已确认卡片时的兼容日期：多程/往返按程定义取各自首个日期。"""
    cond = order.conditions or {}
    from app.services.trip_legs import leg_definitions

    defs = leg_definitions(order)
    if defs:
        trips: list[dict] = []
        for item in defs:
            dates = item.get("dates") or []
            if dates:
                trips.append({"date": str(dates[0])[:10], "label": item.get("label") or ""})
        if trips:
            return trips
    if cond.get("date"):
        return [{"date": str(cond["date"])[:10], "label": ""}]
    if cond.get("date_start") and cond.get("date_end"):
        return [{"date": str(cond["date_start"])[:10], "label": ""}]
    return []
