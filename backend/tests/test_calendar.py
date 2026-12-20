"""ics 日历生成测试。"""

from datetime import timedelta

from app.enums import OrderCategory, ReceiptAction
from app.models import Receipt
from app.services.calendar import build_order_ics
from app.services.clock import now_utc

from factories import make_order


def _executed_receipt(order_id: int, order_no: str) -> Receipt:
    return Receipt(
        order_id=order_id,
        action=ReceiptAction.EXECUTED,
        detail={"order_no": order_no, "total_price": 360},
        created_at=now_utc() + timedelta(minutes=1),
    )


def test_ticket_ics_contains_summary_and_order_no():
    order = make_order()  # 周六·梵高光影艺术展, conditions.date=2026-12-26
    order.id = 7
    ics = build_order_ics(order, [_executed_receipt(7, "TK-ABC12345")])

    assert ics.startswith("BEGIN:VCALENDAR")
    assert "SUMMARY:周六·梵高光影艺术展（替你等已订）" in ics
    assert "TK-ABC12345" in ics
    assert "DTSTART:20261226T100000" in ics  # 票务默认 10:00 开始
    assert "\r\n" in ics  # RFC 5545 要求 CRLF
    assert ics.count("BEGIN:VEVENT") == 1


def test_restaurant_ics_uses_time_slot_start():
    order = make_order()
    order.category = OrderCategory.RESTAURANT
    order.target = "海底捞·软件园店"
    order.conditions = {"date": "2026-12-26", "time_slot": "19:00-20:30"}
    order.id = 8
    ics = build_order_ics(order, [_executed_receipt(8, "RS-XYZ99999")])

    assert "DTSTART:20261226T190000" in ics  # 用时段开始 19:00
    assert "海底捞·软件园店" in ics


def test_flight_ics_default_start():
    order = make_order()
    order.category = OrderCategory.FLIGHT
    order.target = "MU5108"
    order.conditions = {"date": "2027-02-14", "flight_no": "MU5108"}
    order.id = 9
    ics = build_order_ics(order, [])

    assert "DTSTART:20270214T090000" in ics  # 航班默认 09:00
    assert "官方订单: 见回执" in ics
