"""Mock 黄牛/骗子来源：只能发"非官方高价"事件。

合规设计（设计方案 §1.3）：本系统对黄牛来源**没有任何预订入口**，
其事件一律被规则引擎拦截并写 BLOCKED 回执，绝不触达用户主流程。
"""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType
from app.services.event_bus import EventBus

from .base import MockServiceBase


class MockScalperSource(MockServiceBase):
    def __init__(self, session_factory: sessionmaker, bus: EventBus) -> None:
        super().__init__(session_factory, bus)

    def emit_offer(self, target: str, date: str, price: int, quantity: int) -> dict:
        """黄牛报价：非官方渠道的高价票，用于演示拦截。"""
        payload = {
            "target": target,
            "date": date,
            "price": price,
            "quantity": quantity,
            "source_desc": "黄牛群",
        }
        return self._emit(EventSource.SCALPER, EventChannel.UNOFFICIAL, EventType.REFUND, payload)
