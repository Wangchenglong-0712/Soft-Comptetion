"""测试工厂：构造最小可用的领域对象。"""

from datetime import timedelta

from app.enums import (
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
)
from app.models import DelegationOrder, MonitorEvent
from app.models.base import now_utc


def make_order(**overrides) -> DelegationOrder:
    """默认：周六·梵高光影艺术展 蹲 2 张，单件预算 200，草稿状态。"""
    defaults = dict(
        target="周六·梵高光影艺术展",
        category=OrderCategory.TICKET,
        status=OrderStatus.DRAFT,
        conditions={"date": "2026-12-26"},
        quantity=2,
        budget_max=200,
        alternatives=["周日场"],
        valid_until=now_utc() + timedelta(days=5),
        allowed_channels=["official"],
    )
    defaults.update(overrides)
    return DelegationOrder(**defaults)


def make_event(**overrides) -> MonitorEvent:
    """默认：官方渠道的展览退票事件。"""
    defaults = dict(
        event_id="evt-test-0001",
        source=EventSource.TICKET,
        channel=EventChannel.OFFICIAL,
        type=EventType.REFUND,
        payload={
            "target": "周六·梵高光影艺术展",
            "date": "2026-12-26",
            "price": 180,
            "quantity": 2,
        },
    )
    defaults.update(overrides)
    return MonitorEvent(**defaults)
