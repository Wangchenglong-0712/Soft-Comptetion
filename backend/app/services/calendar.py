"""ics 日历生成：成交后一键加入日历（官方订单号随行）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.enums import OrderCategory
from app.models import DelegationOrder, Receipt

_PROD_ID = "-//wait4you//替你等//CN"

_DEFAULT_START_HOUR = {
    OrderCategory.TICKET: (10, 0),
    OrderCategory.RESTAURANT: (19, 0),
    OrderCategory.FLIGHT: (9, 0),
}


def _escape(text: str) -> str:
    """ics 文本转义。"""
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\n", "\\n")
    )


def _event_times(order: DelegationOrder) -> tuple[str, str]:
    """VEVENT 起止时间（本地浮动时间，演示日历足够可靠）。"""
    date_str = (order.conditions or {}).get("date") or "20260101"
    day = date_str.replace("-", "")
    slot = str((order.conditions or {}).get("time_slot") or "")

    hour, minute = _DEFAULT_START_HOUR.get(order.category, (10, 0))
    if "-" in slot and ":" in slot:
        try:
            hour, minute = (int(x) for x in slot.split("-")[0].split(":")[:2])
        except (ValueError, IndexError):
            pass

    start = datetime.strptime(f"{day}T{hour:02d}{minute:02d}", "%Y%m%dT%H%M")
    end = start + timedelta(hours=3)
    return start.strftime("%Y%m%dT%H%M00"), end.strftime("%Y%m%dT%H%M00")


def build_order_ics(order: DelegationOrder, executed_receipts: list[Receipt]) -> str:
    """为已成交委托单生成 VCALENDAR 文本（CRLF 行分隔，符合 RFC 5545）。"""
    order_nos = [
        str(r.detail.get("order_no"))
        for r in executed_receipts
        if r.detail.get("order_no")
    ]
    start, end = _event_times(order)
    description = "官方订单: " + (" / ".join(order_nos) if order_nos else "见回执")
    description += " · 由「替你等」监测提醒并在官方渠道完成下单"

    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        f"PRODID:{_PROD_ID}",
        "CALSCALE:GREGORIAN",
        "BEGIN:VEVENT",
        f"UID:{order.id}@wait4you",
        f"SUMMARY:{_escape(order.target)}（替你等已订）",
        f"DTSTART:{start}",
        f"DTEND:{end}",
        f"DESCRIPTION:{_escape(description)}",
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return "\r\n".join(lines) + "\r\n"
