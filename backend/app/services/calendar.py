"""ics 日历生成：成交后一键加入日历（官方订单号随行）。

- 非航班（票务/餐厅）：单事件，按日期与默认/时段开始时间；
- 航班：优先使用「已订行程」（真实事件日期、起飞时刻、航班号、机场、时长；往返两程各一条）；
  没有行程明细时沿用旧默认（09:00、委托条件日期）。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder, Receipt, User

_PROD_ID = "-//wingwatch//望航//CN"

_DEFAULT_START_HOUR = {
    OrderCategory.TICKET: (10, 0),
    OrderCategory.RESTAURANT: (19, 0),
    OrderCategory.FLIGHT: (9, 0),
}


def _escape(text: str) -> str:
    """ics 文本转义。"""
    return (
        str(text)
        .replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _parse_hhmm(raw: str | None) -> tuple[int, int] | None:
    text = str(raw or "").strip()[:5]
    if ":" not in text:
        return None
    try:
        hour, minute = (int(x) for x in text.split(":"))
    except (ValueError, TypeError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour, minute


def _event_times(order: DelegationOrder) -> tuple[str, str]:
    """VEVENT 起止时间（本地浮动时间，演示日历足够可靠）。"""
    cond = order.conditions or {}
    date_str = cond.get("date") or cond.get("date_start") or "20260101"
    day = str(date_str)[:10].replace("-", "")
    slot = str(cond.get("time_slot") or "")

    hour, minute = _DEFAULT_START_HOUR.get(order.category, (10, 0))
    if "-" in slot and ":" in slot:
        try:
            hour, minute = (int(x) for x in slot.split("-")[0].split(":")[:2])
        except (ValueError, IndexError):
            pass

    start = datetime.strptime(f"{day}T{hour:02d}{minute:02d}", "%Y%m%dT%H%M")
    end = start + timedelta(hours=3)
    return start.strftime("%Y%m%dT%H%M00"), end.strftime("%Y%m%dT%H%M00")


def _flight_times(booking: dict) -> tuple[str, str, str]:
    """返回 (起始本地日期时间, 结束, 展示用起飞时间 HH:MM)。"""
    day = str(booking.get("date") or "").replace("-", "")
    hour, minute = _parse_hhmm(booking.get("depart_time")) or _DEFAULT_START_HOUR[
        OrderCategory.FLIGHT
    ]
    start = datetime.strptime(f"{day}T{hour:02d}{minute:02d}", "%Y%m%dT%H%M")
    duration_min = int(booking.get("duration_min") or 0)
    if duration_min <= 0:
        duration_min = 120
    end = start + timedelta(minutes=max(15, duration_min))
    return (
        start.strftime("%Y%m%dT%H%M00"),
        end.strftime("%Y%m%dT%H%M00"),
        f"{hour:02d}:{minute:02d}",
    )


def _order_nos(executed_receipts: list[Receipt]) -> list[str]:
    return [str(r.detail.get("order_no")) for r in executed_receipts if r.detail.get("order_no")]


def _flight_events(order: DelegationOrder, order_nos: list[str], bookings: list[dict]) -> list[str]:
    order_no_text = " / ".join(order_nos) if order_nos else "见回执"
    events: list[str] = []
    for index, booking in enumerate(bookings):
        start, end, hhmm = _flight_times(booking)
        flight_no = str(booking.get("flight_no") or "")
        route = str(booking.get("route") or order.target)
        label = str(booking.get("label") or "")
        label_part = f"（{label}）" if label else ""
        summary = f"{route} {flight_no}{label_part}（望航已订）".replace("  ", " ").strip()
        description = (
            f"航班 {flight_no or '见官方订单'} · {booking.get('date')} {hhmm} 起飞"
            f" · 官方订单: {order_no_text} · 由「望航」监测提醒并在官方渠道完成下单"
        )
        events.append(
            "\r\n".join(
                [
                    "BEGIN:VEVENT",
                    f"UID:{order.id}-{index}@wingwatch",
                    f"SUMMARY:{_escape(summary)}",
                    f"DTSTART:{start}",
                    f"DTEND:{end}",
                    f"DESCRIPTION:{_escape(description)}",
                    "END:VEVENT",
                ]
            )
        )
    return events


def build_order_ics(
    order: DelegationOrder,
    executed_receipts: list[Receipt],
    bookings: list[dict] | None = None,
) -> str:
    """为已成交委托单生成 VCALENDAR 文本（CRLF 行分隔，符合 RFC 5545）。"""
    order_nos = _order_nos(executed_receipts)
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{_PROD_ID}",
        "CALSCALE:GREGORIAN",
    ]
    if order.category is OrderCategory.FLIGHT and bookings:
        lines.extend(_flight_events(order, order_nos, bookings))
    else:
        description = "官方订单: " + (" / ".join(order_nos) if order_nos else "见回执")
        description += " · 由「望航」监测提醒并在官方渠道完成下单"
        start, end = _event_times(order)
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{order.id}@wingwatch",
                f"SUMMARY:{_escape(order.target + '（望航已订）')}",
                f"DTSTART:{start}",
                f"DTEND:{end}",
                f"DESCRIPTION:{_escape(description)}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"


_STATUS_WATCH_LABELS = {
    OrderStatus.WATCHING: "盯守中",
    OrderStatus.TRIGGERED: "待确认",
    OrderStatus.AWAITING_PAYMENT: "待付款",
}


def _watch_event_lines(order: DelegationOrder) -> list[str]:
    """进行中委托的日历占位事件：仅标注目标日期/预算，不伪造出票或航班号。"""
    cond = order.conditions or {}
    if not (cond.get("date") or cond.get("date_start")):
        return []
    start, end = _event_times(order)
    status_label = _STATUS_WATCH_LABELS.get(order.status, "盯守中")
    budget = cond.get("budget_max")
    if budget in (None, ""):
        budget = getattr(order, "budget_max", None)
    parts = [f"望航{status_label}：{order.target}"]
    if budget not in (None, ""):
        parts.append(f"预算 ¥{budget}")
    if order.quantity:
        parts.append(f"{order.quantity} 张")
    parts.append("尚未出票/未确认，命中后需本人确认并走官方渠道")
    description = " · ".join(parts)
    return [
        "\r\n".join(
            [
                "BEGIN:VEVENT",
                f"UID:watch-{order.id}@wingwatch",
                f"SUMMARY:{_escape(f'望航{status_label}：{order.target}')}",
                f"DTSTART:{start}",
                f"DTEND:{end}",
                f"DESCRIPTION:{_escape(description)}",
                "END:VEVENT",
            ]
        )
    ]


def build_user_calendar_ics(session_factory, user_id: str) -> str | None:
    """生成用户级只读 ICS 订阅源：已出票行程 + 进行中盯守占位；用户不存在返回 None。"""
    from app.services.itinerary import collect_bookings

    with session_factory() as session:
        if session.get(User, user_id) is None:
            return None
        orders = list(
            session.scalars(
                select(DelegationOrder)
                .where(DelegationOrder.user_id == user_id)
                .order_by(DelegationOrder.id.asc())
            ).all()
        )
        lines = [
            "BEGIN:VCALENDAR",
            "VERSION:2.0",
            f"PRODID:{_PROD_ID}",
            "CALSCALE:GREGORIAN",
            "METHOD:PUBLISH",
            "X-WR-CALNAME:望航行程",
            "X-WR-CALDESC:望航只读订阅：盯守中委托与已订行程（以官方订单为准）",
        ]
        for order in orders:
            if order.status is OrderStatus.EXECUTED:
                receipts = list(
                    session.scalars(
                        select(Receipt)
                        .where(Receipt.order_id == order.id)
                        .order_by(Receipt.id.asc())
                    ).all()
                )
                bookings = collect_bookings(session, order)
                if order.category is OrderCategory.FLIGHT and bookings:
                    lines.extend(_flight_events(order, _order_nos(receipts), bookings))
                else:
                    order_nos = _order_nos(receipts)
                    description = (
                        "官方订单: " + (" / ".join(order_nos) if order_nos else "见回执")
                    ) + " · 由「望航」监测提醒并在官方渠道完成下单"
                    start, end = _event_times(order)
                    lines.extend(
                        [
                            "BEGIN:VEVENT",
                            f"UID:{order.id}@wingwatch",
                            f"SUMMARY:{_escape(order.target + '（望航已订）')}",
                            f"DTSTART:{start}",
                            f"DTEND:{end}",
                            f"DESCRIPTION:{_escape(description)}",
                            "END:VEVENT",
                        ]
                    )
            elif order.status in _STATUS_WATCH_LABELS:
                lines.extend(_watch_event_lines(order))
    lines.append("END:VCALENDAR")
    return "\r\n".join(lines) + "\r\n"
