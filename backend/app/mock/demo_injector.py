"""演示控制台后端：预置《设计方案 §7》演示脚本的一键注入动作。

答辩时在 PC 看板点击按钮 -> 调用这些方法 -> 事件秒级驱动全链路。
"""

from __future__ import annotations

from datetime import timedelta

from app.mock.flight_service import MockFlightService
from app.mock.restaurant_service import MockRestaurantService
from app.mock.scalper_source import MockScalperSource
from app.mock.ticket_service import MockTicketService
from app.services.clock import shanghai_now


class DemoInjector:
    def __init__(
        self,
        ticket: MockTicketService,
        restaurant: MockRestaurantService,
        flight: MockFlightService,
        scalper: MockScalperSource,
    ) -> None:
        self._ticket = ticket
        self._restaurant = restaurant
        self._flight = flight
        self._scalper = scalper

    def inject_refund_exhibition(self, quantity: int = 2, price: int = 180) -> dict:
        """演示 1：周六展览出现官方退票（预算内，数量足）。"""
        return self._ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price, quantity)

    def inject_hotpot_vacancy(self, seats: int = 4) -> dict:
        """演示 2：火锅店周六晚黄金时段出现空桌。"""
        return self._restaurant.emit_vacancy(
            "海底捞·软件园店", "2026-12-26", "19:00-20:30", seats
        )

    def inject_flight_one_left(self, price: int = 780, seats: int = 1) -> dict:
        """演示 3：机票降价但只剩一张（触发"部分接受"决策）。"""
        return self._flight.emit_price_drop("MU5108", "2027-02-14", price, seats)

    def inject_flight_soon(self, price: int = 780, seats: int = 2, *, adcode: str = "350100") -> dict:
        """演示 5：后天出行机票降价（附带目的地真实天气预报——高德 API 点缀）。"""
        date = (shanghai_now().date() + timedelta(days=2)).isoformat()
        return self._flight.emit_price_drop("MU5209", date, price, seats, adcode=adcode)

    def inject_scalper_high_price(self, price: int = 450, quantity: int = 2) -> dict:
        """演示 4：黄牛高价票（非官方 + 超预算，应被规则引擎当场拦截）。"""
        return self._scalper.emit_offer("周六·梵高光影艺术展", "2026-12-26", price, quantity)
