"""监视引擎：事件流 → 匹配蹲守中的委托单 → 触发决策卡 / 写拦截回执。

链路：订阅事件总线 → 目标匹配（含日期过滤）→ 规则评估 →
  - 通过：WATCHING→TRIGGERED + 决策卡 + MATCHED 回执 + 通知
  - 不通过：BLOCKED 回执（含拦截原因），不打扰用户、不改状态
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.card_generator import CardGenerator
from app.engines.rule_engine import RuleEngine
from app.engines.state_machine import transition
from app.enums import EventSource, OrderCategory, OrderStatus, ReceiptAction
from app.models import DelegationOrder, DecisionCard, MonitorEvent
from app.services.event_bus import EventBus
from app.services.notifier import LoggingNotifier, Notifier
from app.services.receipt_service import record_receipt
from app.services.text import normalized_match

logger = logging.getLogger(__name__)

# 事件来源与委托单类别的对应；黄牛什么都倒卖，全部类别都评估（然后必然被拦截）
SOURCE_CATEGORIES: dict[EventSource, frozenset[OrderCategory]] = {
    EventSource.TICKET: frozenset({OrderCategory.TICKET}),
    EventSource.RESTAURANT: frozenset({OrderCategory.RESTAURANT}),
    EventSource.FLIGHT: frozenset({OrderCategory.FLIGHT}),
    EventSource.SCALPER: frozenset(
        {OrderCategory.TICKET, OrderCategory.RESTAURANT, OrderCategory.FLIGHT}
    ),
}


def _event_target(event: dict) -> str:
    payload = event.get("payload") or {}
    if event.get("source") == "flight":
        # 航线优先（航线级蹲守），其次航班号
        return str(payload.get("route") or payload.get("flight_no") or "")
    return str(payload.get("target") or payload.get("restaurant") or "")


class MonitorEngine:
    def __init__(
        self,
        session_factory: sessionmaker,
        bus: EventBus,
        *,
        rule_engine: RuleEngine | None = None,
        card_generator: CardGenerator | None = None,
        notifier: Notifier | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._rule_engine = rule_engine or RuleEngine()
        self._card_generator = card_generator or CardGenerator()
        self._notifier = notifier or LoggingNotifier()
        self._unsubscribe = bus.subscribe(self.handle_event)

    def close(self) -> None:
        """退订事件总线。"""
        self._unsubscribe()

    def handle_event(self, event: dict) -> list[DecisionCard]:
        """事件入口（由总线调用）。返回本次生成的决策卡。"""
        cards: list[DecisionCard] = []
        try:
            categories = SOURCE_CATEGORIES.get(EventSource(event.get("source")), frozenset())
        except ValueError:
            logger.warning("未知事件来源，忽略: %r", event.get("source"))
            return cards
        if not categories:
            return cards

        to_notify: list[tuple[DelegationOrder, DecisionCard]] = []
        with self._session_factory.begin() as session:
            candidates = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status.in_(
                        [OrderStatus.WATCHING, OrderStatus.TRIGGERED]
                    )
                )
            ).all()
            for order in candidates:
                if order.category not in categories:
                    continue
                if not self._matches(order, event):
                    continue

                result = self._rule_engine.evaluate(order, event)
                if result.passed:
                    # 已有待确认卡片时不重复触发（确认窗口结束回蹲后再评估）
                    if order.status is not OrderStatus.WATCHING:
                        continue
                    transition(order, OrderStatus.TRIGGERED)
                    event_row = session.scalars(
                        select(MonitorEvent).where(
                            MonitorEvent.event_id == event.get("event_id")
                        )
                    ).one()
                    card = self._card_generator.generate(
                        session, order, event_row, event, result
                    )
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.MATCHED,
                        {"event_id": event.get("event_id"), "reasons": result.reasons},
                    )
                    cards.append(card)
                    to_notify.append((order, card))
                else:
                    # 拦截（黄牛/超预算）：蹲守中或等确认中都要留审计回执，但绝不打扰用户
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.BLOCKED,
                        {"event_id": event.get("event_id"), "violations": result.violations},
                    )
                    # 看板红色标记"已拦截"（手机不被打扰）
                    self._notifier.notify_blocked(order, event, result.violations)

        # 提交成功后再通知（W4 时 Notifier 变成 WebSocket 推送）
        for order, card in to_notify:
            self._notifier.notify(order, card)
        return cards

    def _matches(self, order: DelegationOrder, event: dict) -> bool:
        """目标与日期匹配。日期不符视为不相干事件：静默忽略，不写回执。"""
        payload = event.get("payload") or {}
        order_date = (order.conditions or {}).get("date")
        event_date = payload.get("date")
        if order_date and event_date and order_date != event_date:
            return False

        target = _event_target(event)
        if normalized_match(order.target, target):
            return True

        # 航班兜底：航线级蹲守（无具体航班号）或按 conditions.flight_no 精确匹配
        if order.category is OrderCategory.FLIGHT:
            order_route = (order.conditions or {}).get("route")
            if order_route and normalized_match(order_route, payload.get("route")):
                return True
            wanted = (order.conditions or {}).get("flight_no")
            return bool(wanted) and wanted == payload.get("flight_no")
        return False
