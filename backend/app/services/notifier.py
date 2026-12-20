"""通知服务：W3 为日志占位；生产运行时由 WSNotifier 把消息实时广播到前端。"""

from __future__ import annotations

import logging
from typing import Protocol

from app.models import DelegationOrder, DecisionCard

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify(self, order: DelegationOrder, card: DecisionCard) -> None: ...

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None: ...


class LoggingNotifier:
    """占位实现：只写日志，先把链路打通（单测默认用它）。"""

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        logger.info("决策卡待推送: order=%s card=#%s %s", order.target, card.id, card.title)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        logger.info("事件被规则拦截: order=%s violations=%s", order.target, violations)
