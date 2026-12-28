"""演示控制台后端：机票故事线的一键注入动作（聚焦场景）。

答辩时在 PC 看板点击按钮 -> 调用这些方法 -> 事件秒级驱动全链路。
旧的多品类场景（展览/火锅）保留，证明架构可跨品类扩展。
"""

from __future__ import annotations

from datetime import date, timedelta

from app.mock.flight_service import MockFlightService
from app.mock.restaurant_service import MockRestaurantService
from app.mock.scalper_source import MockScalperSource
from app.mock.ticket_service import MockTicketService
from app.services.clock import next_weekday, shanghai_now

# 演示航线；日期均按演示当天动态派生，避免固定日期随时间流逝导致匹配失效
ROUTE = "福州-成都"


def flight_demo_date(today: date | None = None) -> str:
    """最近一个尚未过去的 2 月 14 日（与自然语言解析器的年份规则一致）。"""
    base = today or shanghai_now().date()
    year = base.year if (2, 14) >= (base.month, base.day) else base.year + 1
    return date(year, 2, 14).isoformat()


def weekend_demo_date(today: date | None = None) -> str:
    """下一个周六（今天即周六则取今天）。"""
    return next_weekday(5, today or shanghai_now().date()).isoformat()


FLIGHT_DATE = flight_demo_date()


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

    # ---------- 机票故事线（主演示） ----------

    def inject_flight_price_drop(self) -> dict:
        """演示 1：主航班降价（先静默挂竞品价，决策卡自动给出同航线对比）。"""
        # 竞品静默挂价（不发事件，避免对用户产生拦截噪音）
        flight_date = flight_demo_date()
        self._flight.set_price(
            "MU5209", flight_date, 820, 3, route=ROUTE, depart_time="19:30"
        )
        return self._flight.emit_price_drop(
            "MU5108", flight_date, 780, 2, route=ROUTE, depart_time="21:00"
        )

    def inject_flight_one_left(self, price: int = 780, seats: int = 1) -> dict:
        """演示 2：降价但只剩一张（触发"部分接受"决策）。"""
        return self._flight.emit_price_drop(
            "MU5108", flight_demo_date(), price, seats, route=ROUTE, depart_time="21:00"
        )

    def inject_flight_price_up(self, price: int = 1280, seats: int = 2) -> dict:
        """演示 3：突发涨价超预算（条件不满足 → 过滤，不打扰用户）。"""
        return self._flight.emit_price_drop(
            "MU5108", flight_demo_date(), price, seats, route=ROUTE, depart_time="21:00"
        )

    def inject_flight_wrong_time(self, price: int = 750, seats: int = 2) -> dict:
        """演示 4：早班时段不符（蹲晚班的用户不该被打扰）。"""
        return self._flight.emit_price_drop(
            "3U8962", flight_demo_date(), price, seats, route=ROUTE, depart_time="07:40"
        )

    def inject_flight_soon(
        self, price: int = 780, seats: int = 2, *, adcode: str = "350100"
    ) -> dict:
        """演示 5：后天出行机票降价（附带目的地真实天气预报——高德 API）。"""
        date = (shanghai_now().date() + timedelta(days=2)).isoformat()
        return self._flight.emit_price_drop(
            "MU5209", date, price, seats, adcode=adcode, route=ROUTE, depart_time="20:10"
        )

    def inject_scalper_flight(self, price: int = 280, quantity: int = 2) -> dict:
        """演示 6：黄牛"内部渠道"低价票（非官方 → 当场拦截，便宜也不碰）。"""
        return self._scalper.emit_offer(
            f"MU5108 {ROUTE}", flight_demo_date(), price, quantity
        )

    # ---------- 跨品类扩展场景（保留，验证架构通用性） ----------

    def inject_refund_exhibition(self, quantity: int = 2, price: int = 180) -> dict:
        """扩展：周六展览出现官方退票。"""
        return self._ticket.emit_refund("周六·梵高光影艺术展", weekend_demo_date(), price, quantity)

    def inject_hotpot_vacancy(self, seats: int = 4) -> dict:
        """扩展：火锅店周六晚黄金时段出现空桌。"""
        return self._restaurant.emit_vacancy(
            "海底捞·软件园店", weekend_demo_date(), "19:00-20:30", seats
        )

    def inject_scalper_high_price(self, price: int = 450, quantity: int = 2) -> dict:
        """扩展：黄牛高价展览票（非官方 + 超预算）。"""
        return self._scalper.emit_offer("周六·梵高光影艺术展", weekend_demo_date(), price, quantity)
