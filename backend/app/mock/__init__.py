"""演示用 Mock 服务集群：官方票务/餐厅/机票 + 黄牛来源 + 一键注入器。"""

from .base import BookingResult, MockSoldOutError
from .demo_injector import DemoInjector
from .flight_service import MockFlightService
from .restaurant_service import MockRestaurantService
from .scalper_source import MockScalperSource
from .ticket_service import MockTicketService

__all__ = [
    "BookingResult",
    "MockSoldOutError",
    "DemoInjector",
    "MockTicketService",
    "MockRestaurantService",
    "MockFlightService",
    "MockScalperSource",
]
