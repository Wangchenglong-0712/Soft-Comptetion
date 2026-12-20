"""数据模型包：import 本包即完成全部模型注册。"""

from .base import Base
from .decision_card import DecisionCard
from .delegation_order import DelegationOrder
from .flight_poll_log import FlightPollLog
from .monitor_event import MonitorEvent
from .price_snapshot import FlightPriceSnapshot
from .receipt import Receipt
from .user import User

__all__ = [
    "Base",
    "DelegationOrder",
    "MonitorEvent",
    "DecisionCard",
    "Receipt",
    "FlightPriceSnapshot",
    "FlightPollLog",
    "User",
]
