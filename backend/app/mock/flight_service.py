"""Mock 官方机票服务：降价事件 + 下单接口（演示场景 3）。"""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType
from app.services.event_bus import EventBus

from .base import BookingResult, MockServiceBase, MockSoldOutError, _order_no


class MockFlightService(MockServiceBase):
    """内部维护余票：(航班号, 日期) -> {price, seats}。"""

    def __init__(self, session_factory: sessionmaker, bus: EventBus) -> None:
        super().__init__(session_factory, bus)
        self._inventory: dict[tuple[str, str], dict] = {}

    def emit_price_drop(
        self,
        flight_no: str,
        date: str,
        price: int,
        seats: int,
        adcode: str | None = None,
        route: str | None = None,
        depart_time: str | None = None,
    ) -> dict:
        """降价出现：某航班降至 price 元、余 seats 张。

        route（如 "福州-成都"）与 depart_time（如 "21:00"）用于
        航线级匹配、时段偏好规则与竞品价格对比。
        """
        payload = {"flight_no": flight_no, "date": date, "price": price, "seats": seats}
        if adcode:
            payload["adcode"] = adcode
        if route:
            payload["route"] = route
        if depart_time:
            payload["depart_time"] = depart_time
        event = self._emit(EventSource.FLIGHT, EventChannel.OFFICIAL, EventType.PRICE_DROP, payload)
        self._inventory[(flight_no, date)] = {
            "price": price,
            "seats": seats,
            "route": route,
            "depart_time": depart_time,
        }
        return event

    def set_price(
        self,
        flight_no: str,
        date: str,
        price: int,
        seats: int,
        route: str | None = None,
        depart_time: str | None = None,
    ) -> None:
        """静默挂价：只更新库存看板，不发布事件（竞品对比预热用）。"""
        self._inventory[(flight_no, date)] = {
            "price": price,
            "seats": seats,
            "route": route,
            "depart_time": depart_time,
        }

    def current_prices(
        self, route: str, *, exclude: str | None = None, limit: int = 2
    ) -> list[dict]:
        """同航线在售航班现价（决策卡竞品对比用），价格升序。"""
        items: list[dict] = []
        for (flight_no, date), inv in self._inventory.items():
            if inv.get("route") != route or flight_no == exclude:
                continue
            if inv["seats"] <= 0:
                continue
            items.append(
                {
                    "flight_no": flight_no,
                    "date": date,
                    "depart_time": inv.get("depart_time") or "",
                    "price": inv["price"],
                    "seats": inv["seats"],
                }
            )
        items.sort(key=lambda x: x["price"])
        return items[:limit]

    def reset(self) -> None:
        """演示重置：清空内部余票。"""
        self._inventory.clear()

    def book_flight(self, flight_no: str, date: str, quantity: int) -> BookingResult:
        """官方渠道下单；余票不足抛 MockSoldOutError（演示"降价但只剩一张"）。"""
        entry = self._inventory.get((flight_no, date))
        available = entry["seats"] if entry else 0
        if quantity <= 0 or quantity > available:
            raise MockSoldOutError(requested=quantity, available=available)
        entry["seats"] -= quantity
        return BookingResult(
            order_no=_order_no("FL"), unit_price=entry["price"], quantity=quantity
        )
