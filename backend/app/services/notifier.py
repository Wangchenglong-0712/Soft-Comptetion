"""通知服务：Notifier 协议、日志占位实现与多通道组合（各通道故障互不影响）。"""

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


class MultiNotifier:
    """按顺序扇出到多个通知通道；单个通道抛错只记日志，不影响其余通道与主链路。"""

    def __init__(self, notifiers: list) -> None:
        self._notifiers = list(notifiers)

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        for notifier in self._notifiers:
            try:
                notifier.notify(order, card)
            except Exception:  # noqa: BLE001  # 通知失败绝不打断业务
                logger.exception("通知通道异常（忽略）: %r", notifier)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        for notifier in self._notifiers:
            try:
                notifier.notify_blocked(order, event, violations)
            except Exception:  # noqa: BLE001
                logger.exception("通知通道异常（忽略）: %r", notifier)
