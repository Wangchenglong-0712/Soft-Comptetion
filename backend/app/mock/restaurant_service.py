"""Mock 官方餐厅服务：空位事件 + 订位接口（演示场景 2）。"""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType
from app.services.event_bus import EventBus

from .base import BookingResult, MockServiceBase, MockSoldOutError, _order_no


class MockRestaurantService(MockServiceBase):
    """内部维护空位：(店名, 日期, 时段) -> 可容纳人数。"""

    def __init__(self, session_factory: sessionmaker, bus: EventBus) -> None:
        super().__init__(session_factory, bus)
        self._tables: dict[tuple[str, str, str], dict] = {}

    def emit_vacancy(self, restaurant: str, date: str, time_slot: str, seats: int) -> dict:
        """空位出现：某店某时段出现一张可容纳 seats 人的空桌。"""
        payload = {
            "restaurant": restaurant,
            "date": date,
            "time_slot": time_slot,
            "seats": seats,
        }
        event = self._emit(EventSource.RESTAURANT, EventChannel.OFFICIAL, EventType.VACANCY, payload)
        self._tables[(restaurant, date, time_slot)] = {"seats": seats}
        return event

    def reset(self) -> None:
        """演示重置：清空内部空位。"""
        self._tables.clear()

    def book_table(self, restaurant: str, date: str, time_slot: str, party_size: int) -> BookingResult:
        """官方渠道订位；人数超出空桌容量抛 MockSoldOutError。"""
        entry = self._tables.get((restaurant, date, time_slot))
        available = entry["seats"] if entry else 0
        if party_size <= 0 or party_size > available:
            raise MockSoldOutError(requested=party_size, available=available)
        entry["seats"] -= party_size
        return BookingResult(
            order_no=_order_no("RS"), unit_price=0, quantity=party_size
        )
