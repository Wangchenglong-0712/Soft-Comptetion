"""WebSocket 连接管理与实时广播桥（两端分离：管理员端 / 用户端）。

- 管理员端连接（首帧鉴权为管理员）收全部消息：事件流、拦截审计、卡片、提醒、巡检；
- 用户端连接（首帧鉴权为用户）只收属于自己的消息：决策卡、提醒、订单变更；
- 引擎层同步 publish → run_coroutine_threadsafe 投递到事件循环；未绑定 loop 时静默降级。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import WebSocket

from app.models import DecisionCard, DelegationOrder
from app.services.clock import utc_to_local
from app.services.share_recipients import order_recipient_ids

logger = logging.getLogger(__name__)

logger = logging.getLogger(__name__)


class ConnectionManager:
    """维护 WS 连接及角色：{websocket: (is_admin, user_id)}。"""

    def __init__(self) -> None:
        self._active: dict[WebSocket, tuple[bool, str | None]] = {}

    async def connect(
        self,
        websocket: WebSocket,
        *,
        is_admin: bool = False,
        user_id: str | None = None,
        accepted: bool = False,
    ) -> None:
        if not accepted:
            await websocket.accept()
        self._active[websocket] = (is_admin, None if is_admin else user_id)

    def disconnect(self, websocket: WebSocket) -> None:
        self._active.pop(websocket, None)

    async def broadcast(
        self,
        message: dict,
        *,
        admin_only: bool = False,
        user_id: str | None = None,
        user_ids: set[str] | list[str] | None = None,
    ) -> int:
        """按角色投递：admin_only 只发管理员；user_id/user_ids 发管理员 + 对应用户；都不带发全部。"""
        delivered = 0
        dead: list[WebSocket] = []
        targets = set(user_ids) if user_ids is not None else None
        for websocket, (is_admin, uid) in list(self._active.items()):
            if admin_only and not is_admin:
                continue
            if user_id is not None and not (is_admin or uid == user_id):
                continue
            if targets is not None and not (is_admin or uid in targets):
                continue
            try:
                await websocket.send_json(message)
                delivered += 1
            except Exception:  # noqa: BLE001  # 掉线客户端直接剔除
                dead.append(websocket)
        for websocket in dead:
            self.disconnect(websocket)
        return delivered

    @property
    def count(self) -> int:
        return len(self._active)

    def roles(self) -> dict[str, int]:
        """在线连接角色统计（管理员端 / 用户端）。"""
        admins = sum(1 for is_admin, _ in self._active.values() if is_admin)
        return {"admin": admins, "user": len(self._active) - admins}


class WSNotifier:
    """实现 Notifier 协议；另提供事件流/卡片状态广播（按角色路由）。"""

    def __init__(self, manager: ConnectionManager, session_factory=None) -> None:
        self._manager = manager
        self._loop: asyncio.AbstractEventLoop | None = None
        self._session_factory = session_factory
        self.is_in_app = True
        self.channel = "ws"

    def bind_loop(self, loop: asyncio.AbstractEventLoop) -> None:
        """应用 lifespan 启动时绑定事件循环。"""
        self._loop = loop

    # ---- Notifier 协议 ----

    def _recipients(self, order: DelegationOrder) -> list[str]:
        return order_recipient_ids(self._session_factory, order)

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        self._push(
            {"type": "card", "card": self._card_payload(card, order)},
            user_ids=self._recipients(order),
        )

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        self._push(
            {
                "type": "blocked",
                "order_id": order.id,
                "target": order.target,
                "violations": violations,
                "price": (event.get("payload") or {}).get("price"),
            },
            admin_only=True,
        )

    # ---- 看板 / 手机需要的额外广播 ----

    def push_event(self, event: dict) -> None:
        """原始事件流（仅管理员端看板）。"""
        self._push({"type": "event", "event": event}, admin_only=True)

    def push_card_update(self, card: DecisionCard, order: DelegationOrder) -> None:
        """卡片被确认/拒绝后通知前端刷新（管理员 + 订单所属用户）。"""
        self._push(
            {
                "type": "card_update",
                "card_id": card.id,
                "card_status": card.status.value,
                "order_id": order.id,
                "order_status": order.status.value,
            },
            user_ids=self._recipients(order),
        )

    def push_deadline_warning(self, order: DelegationOrder, hours_left: float) -> None:
        """委托单临近截止的温和提醒（管理员 + 订单所属用户）。"""
        self._push(
            {
                "type": "deadline_warning",
                "order_id": order.id,
                "target": order.target,
                "hours_left": hours_left,
            },
            user_ids=self._recipients(order),
        )

    def push_order_update(self, order: DelegationOrder) -> None:
        """委托单状态/条件变更后通知前端刷新（改单、付款闭环等）。"""
        self._push(
            {
                "type": "order_update",
                "order_id": order.id,
                "order_status": order.status.value,
            },
            user_ids=self._recipients(order),
        )

    def push_insight(self, order: DelegationOrder, report: dict) -> None:
        """等待体检卡 / What-if 洞察消息（管理员 + 订单所属用户）。"""
        self._push(
            {
                "type": "insight",
                "order_id": order.id,
                "target": order.target,
                "report": report,
            },
            user_ids=self._recipients(order),
        )

    def push_source_alert(self, alert: dict) -> None:
        """数据源健康度告警（熔断/恢复）：仅管理员端可见。"""
        self._push({"type": "source_health", "alert": alert}, admin_only=True)

    def push_departure_warning(self, order: DelegationOrder, days_left: str) -> None:
        """起飞前提醒：马上要出发了还没蹲到，提示要不要放宽条件。"""
        self._push(
            {
                "type": "departure_warning",
                "order_id": order.id,
                "target": order.target,
                "days_left": days_left,
            },
            user_ids=self._recipients(order),
        )

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> None:
        """出行提醒助手推送（管理员 + 订单所属用户）：订票成功/出发前一天/出发当天。"""
        self._push(
            {
                "type": "reminder",
                "reminder": {
                    "order_id": order.id,
                    "order_target": order.target,
                    **reminder,
                },
            },
            user_ids=self._recipients(order),
        )

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> None:
        """待付款期间行情/余票/官方链接变化提醒（管理员 + 订单所属用户与搭子）。"""
        self._push(
            {
                "type": "payment_change",
                "order_id": order.id,
                "target": order.target,
                "info": info,
            },
            user_ids=self._recipients(order),
        )

    def notify_daily_brief(self, user_id: str, brief: dict) -> None:
        """AI 主动守候简报：只推送给该用户本人（管理员端不展示个人简报正文）。"""
        self._push({"type": "daily_brief", "brief": brief}, user_ids=[user_id])

    def notify_ai_watch(self, user_id: str, payload: dict) -> None:
        """AI 值守回合主动提醒（用户端展示 + 管理端值守室可见）。"""
        self._push(
            {"type": "ai_watch", "payload": payload},
            user_ids=[user_id],
        )

    def push_watch_log(self, log: dict) -> None:
        """AI 值守回合日志实时推送（用户端时间线 + 管理端值守室）。"""
        user_id = log.get("user_id")
        if user_id:
            self._push({"type": "watch_log", "log": log}, user_ids=[str(user_id)])
        else:
            self._push({"type": "watch_log", "log": log}, admin_only=True)

    def push_strategy_proposal(self, proposal: dict) -> None:
        """AI 策略调整建议推送（待用户确认）。"""
        user_id = proposal.get("user_id")
        if user_id:
            self._push(
                {"type": "strategy_proposal", "proposal": proposal},
                user_ids=[str(user_id)],
            )
        else:
            self._push({"type": "strategy_proposal", "proposal": proposal}, admin_only=True)

    def push_ai_action(self, action: dict) -> None:
        """AI 可逆小代办推送（含撤销提示）。"""
        user_id = action.get("user_id")
        if user_id:
            self._push({"type": "ai_action", "action": action}, user_ids=[str(user_id)])
        else:
            self._push({"type": "ai_action", "action": action}, admin_only=True)

    def push_refresh_result(self, order_id: int, user_id: str, stats: dict) -> None:
        """定向查价在后台完成后的结果推送（管理员 + 订单所属用户）。"""
        self._push(
            {
                "type": "refresh_result",
                "order_id": order_id,
                "stats": stats,
            },
            user_ids=[user_id],
        )

    def push_payment_warning(self, order: DelegationOrder, minutes_left: float) -> None:
        """待付款即将到期催办（管理员 + 订单所属用户与搭子）。"""
        self._push(
            {
                "type": "payment_warning",
                "order_id": order.id,
                "target": order.target,
                "minutes_left": minutes_left,
                "deadline_local": utc_to_local(order.payment_deadline_at).strftime("%m-%d %H:%M")
                if order.payment_deadline_at
                else None,
            },
            user_ids=self._recipients(order),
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

    def _push(
        self,
        message: dict,
        *,
        admin_only: bool = False,
        user_id: str | None = None,
        user_ids: list[str] | set[str] | None = None,
    ) -> None:
        loop = self._loop
        if loop is None or loop.is_running() is False:
            logger.debug("WS 未绑定事件循环，跳过广播: %s", message.get("type"))
            return
        asyncio.run_coroutine_threadsafe(
            self._manager.broadcast(
                message, admin_only=admin_only, user_id=user_id, user_ids=user_ids
            ),
            loop,
        )
