"""Mock 官方票务服务：退票事件 + 预订接口（演示场景 1）。"""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType
from app.services.event_bus import EventBus

from .base import BookingResult, MockServiceBase, MockSoldOutError, _order_no


class MockTicketService(MockServiceBase):
    """内部维护可售库存：(展览名, 场次日期) -> {price, qty}。"""

    def __init__(self, session_factory: sessionmaker, bus: EventBus) -> None:
        super().__init__(session_factory, bus)
        self._inventory: dict[tuple[str, str], dict] = {}

    def emit_refund(self, target: str, show_date: str, price: int, quantity: int) -> dict:
        """有人退票：官方渠道出现 quantity 张 price 元的票。"""
        payload = {"target": target, "date": show_date, "price": price, "quantity": quantity}
        event = self._emit(EventSource.TICKET, EventChannel.OFFICIAL, EventType.REFUND, payload)
        item = self._inventory.setdefault((target, show_date), {"price": price, "qty": 0})
        item["price"] = price
        item["qty"] += quantity
        return event

    def reset(self) -> None:
        """演示重置：清空内部库存。"""
        self._inventory.clear()

    def book(self, target: str, show_date: str, quantity: int) -> BookingResult:
        """官方渠道预订；库存不足抛 MockSoldOutError（不做任何风控对抗）。"""
        item = self._inventory.get((target, show_date))
        available = item["qty"] if item else 0
        if quantity <= 0 or quantity > available:
            raise MockSoldOutError(requested=quantity, available=available)
        item["qty"] -= quantity
        return BookingResult(
            order_no=_order_no("TK"), unit_price=item["price"], quantity=quantity
        )
