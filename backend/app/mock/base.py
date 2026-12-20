"""Mock 服务公共基类：事件构造、持久化、总线发布与预订结果。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType
from app.models import MonitorEvent
from app.models.base import now_utc
from app.services.event_bus import EventBus


def build_event(
    source: EventSource, channel: EventChannel, event_type: EventType, payload: dict
) -> dict[str, object]:
    """构造标准化事件字典（总线上的统一信封）。"""
    return {
        "event_id": f"evt-{uuid.uuid4().hex[:12]}",
        "source": source.value,
        "channel": channel.value,
        "type": event_type.value,
        "payload": payload,
        "occurred_at": now_utc().isoformat(timespec="seconds"),
    }


@dataclass(slots=True)
class BookingResult:
    """官方渠道 Mock 预订结果（执行器回写回执用）。"""

    order_no: str
    unit_price: int  # 元；餐厅留位为 0
    quantity: int

    @property
    def total_price(self) -> int:
        return self.unit_price * self.quantity


class MockSoldOutError(RuntimeError):
    """Mock 库存不足（演示"只剩一张"等场景）。"""

    def __init__(self, requested: int, available: int) -> None:
        self.requested = requested
        self.available = available
        super().__init__(f"Mock 库存不足: 需要 {requested}，仅剩 {available}")


def _order_no(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8].upper()}"


class MockServiceBase:
    """事件发布三步：构造 -> 落库 -> 广播。"""

    def __init__(self, session_factory: sessionmaker, bus: EventBus) -> None:
        self._session_factory = session_factory
        self._bus = bus

    def _emit(
        self,
        source: EventSource,
        channel: EventChannel,
        event_type: EventType,
        payload: dict,
    ) -> dict[str, object]:
        event = build_event(source, channel, event_type, payload)
        with self._session_factory.begin() as session:
            session.add(
                MonitorEvent(
                    event_id=str(event["event_id"]),
                    source=source,
                    channel=channel,
                    type=event_type,
                    payload=payload,
                    occurred_at=datetime.fromisoformat(str(event["occurred_at"])),
                )
            )
        self._bus.publish(event)
        return event
