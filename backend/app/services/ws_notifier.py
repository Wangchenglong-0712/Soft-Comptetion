"""WebSocket 连接管理与实时广播桥。

引擎层是同步的（事件总线同步 publish），WS 广播是异步的——
WSNotifier 通过 asyncio.run_coroutine_threadsafe 把消息安全地
投递到事件循环（同线程/跨线程都安全）。
未绑定 loop（单测）时静默降级，绝不影响主链路。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import WebSocket

from app.models import DelegationOrder, DecisionCard

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self) -> None:
        self._active: set[WebSocket] = set()

    async def connect(self, websocket: WebSocket) -> None:
        await websocket.accept()
        self._active.add(websocket)

    def disconnect(self, websocket: WebSocket) -> None:
        self._active.discard(websocket)

    async def broadcast(self, message: dict) -> None:
        dead: list[WebSocket] = []
        for websocket in list(self._active):
            try:
                await websocket.send_json(message)
            except Exception:  # noqa: BLE001  # 掉线客户端直接剔除
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)

    @property
    def count(self) -> int:
        return len(self._active)


class WSNotifier:
    """实现 Notifier 协议；另提供事件流/卡片状态广播。"""

    def __init__(self, manager: ConnectionManager) -> None:
        self._manager = manager
        self._loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """应用 lifespan 启动时绑定事件循环。"""
        self._loop = loop

    # ---- Notifier 协议 ----

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        self._push(
            {
                "type": "card",
                "card": self._card_payload(card, order),
            }
        )

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        self._push(
            {
                "type": "blocked",
                "order_id": order.id,
                "target": order.target,
                "violations": violations,
                "price": (event.get("payload") or {}).get("price"),
            }
        )

    # ---- 看板/手机需要的额外广播 ----

    def push_event(self, event: dict) -> None:
        """原始事件流（看板时间线）。"""
        self._push({"type": "event", "event": event})

    def push_card_update(self, card: DecisionCard, order: DelegationOrder) -> None:
        """卡片被确认/拒绝后通知前端刷新。"""
        self._push(
            {
                "type": "card_update",
                "card_id": card.id,
                "card_status": card.status.value,
                "order_id": order.id,
                "order_status": order.status.value,
            }
        )

    def push_deadline_warning(self, order: DelegationOrder, hours_left: float) -> None:
        """委托单临近截止的温和提醒（看板+手机）。"""
        self._push(
            {
                "type": "deadline_warning",
                "order_id": order.id,
                "target": order.target,
                "hours_left": hours_left,
            }
        )

    def push_order_update(self, order: DelegationOrder) -> None:
        """委托单状态/条件变更后通知前端刷新（改单、付款闭环等）。"""
        self._push(
            {
                "type": "order_update",
                "order_id": order.id,
                "order_status": order.status.value,
            }
        )

    def push_departure_warning(self, order: DelegationOrder, days_left: str) -> None:
        """起飞前提醒：马上要出发了还没蹲到，提示要不要放宽条件。"""
        self._push(
            {
                "type": "departure_warning",
                "order_id": order.id,
                "target": order.target,
                "days_left": days_left,
            }
        )

    # ---- 内部 ----

    @staticmethod
    def _card_payload(card: DecisionCard, order: DelegationOrder) -> dict:
        return {
            "id": card.id,
            "order_id": card.order_id,
            "order_target": order.target,
            "title": card.title,
            "price": card.price,
            "quantity": card.quantity,
            "status": card.status.value,
            "reasons": card.reasons or [],
            "alternatives": card.alternatives or [],
        }

    def _push(self, message: dict) -> None:
        loop = self._loop
        if loop is None or loop.is_running() is False:
            logger.debug("WS 未绑定事件循环，跳过广播: %s", message.get("type"))
            return
        asyncio.run_coroutine_threadsafe(self._manager.broadcast(message), loop)
