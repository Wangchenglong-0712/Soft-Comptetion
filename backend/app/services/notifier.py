"""通知服务：W2 为日志占位；W4 接入 WebSocket 实时推送到手机 H5 与 PC 看板。"""

from __future__ import annotations

import logging
from typing import Protocol

from app.models import DelegationOrder, DecisionCard

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify(self, order: DelegationOrder, card: DecisionCard) -> None: ...


class LoggingNotifier:
    """占位实现：只写日志，先把链路打通。"""

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        logger.info("决策卡待推送: order=%s card=#%s %s", order.target, card.id, card.title)
