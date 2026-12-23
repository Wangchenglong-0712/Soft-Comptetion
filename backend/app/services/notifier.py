"""通知服务：Notifier 协议、日志占位实现与多通道组合（各通道故障互不影响）。"""

from __future__ import annotations

import logging
from typing import Protocol

from app.models import DelegationOrder, DecisionCard

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify(self, order: DelegationOrder, card: DecisionCard) -> None: ...

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None: ...

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> None: ...


class LoggingNotifier:
    """占位实现：只写日志，先把链路打通（单测默认用它）。"""

    is_in_app = True

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        logger.info("决策卡待推送: order=%s card=#%s %s", order.target, card.id, card.title)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        logger.info("事件被规则拦截: order=%s violations=%s", order.target, violations)

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> None:
        logger.info("出行提醒待推送: order=%s %s", order.target, reminder.get("title"))

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> None:
        logger.info("待付款状态变化提醒: order=%s %s", order.target, info.get("message"))

    def notify_daily_brief(self, user_id: str, brief: dict) -> None:
        logger.info("AI 守候简报待推送: user=%s %s", user_id, brief.get("headline"))


class MultiNotifier:
    """按顺序扇出到多个通知通道；单个通道抛错只记日志，不影响其余通道与主链路。"""

    def __init__(self, notifiers: list) -> None:
        self._notifiers = list(notifiers)

    @staticmethod
    def _external_allowed(order: DelegationOrder) -> bool:
        cond = getattr(order, "conditions", None) or {}
        return str(cond.get("notify_external") or "true").strip().lower() not in (
            "false",
            "0",
            "no",
        )

    def _iter_channels(self, order: DelegationOrder):
        external_allowed = self._external_allowed(order)
        for notifier in self._notifiers:
            if not external_allowed and not getattr(notifier, "is_in_app", False):
                continue
            yield notifier

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        for notifier in self._iter_channels(order):
            try:
                notifier.notify(order, card)
            except Exception:  # noqa: BLE001  # 通知失败绝不打断业务
                logger.exception("通知通道异常（忽略）: %r", notifier)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        for notifier in self._iter_channels(order):
            try:
                notifier.notify_blocked(order, event, violations)
            except Exception:  # noqa: BLE001
                logger.exception("通知通道异常（忽略）: %r", notifier)

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> None:
        for notifier in self._iter_channels(order):
            fn = getattr(notifier, "notify_reminder", None)
            if fn is None:
                continue
            try:
                fn(order, reminder)
            except Exception:  # noqa: BLE001  # 通知失败绝不打断业务
                logger.exception("通知通道异常（忽略）: %r", notifier)

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> None:
        for notifier in self._iter_channels(order):
            fn = getattr(notifier, "notify_payment_change", None)
            if fn is None:
                continue
            try:
                fn(order, info)
            except Exception:  # noqa: BLE001
                logger.exception("通知通道异常（忽略）: %r", notifier)

    def notify_daily_brief(self, user_id: str, brief: dict) -> None:
        """AI 守候简报按用户扇出到全部通道（不依赖单条委托；各通道故障互不影响）。"""
        for notifier in self._notifiers:
            fn = getattr(notifier, "notify_daily_brief", None)
            if fn is None:
                continue
            try:
                fn(user_id, brief)
            except Exception:  # noqa: BLE001
                logger.exception("每日简报通知通道异常（忽略）: %r", notifier)
