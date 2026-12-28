"""通知扇出协议实现：日志占位实现、多通道广播（单通道失败不影响其他通道）与结果记录。

MultiNotifier 按通道逐一尝试并可选把每个通道的成功/失败结果交给 recorder（通知通道事件表），
用于「通知通道自检」展示最近投递结果与降级/回退判断；外部通道全部失败时站内 WS 仍尽力送达。
"""

from __future__ import annotations

import logging
from typing import Protocol

from app.models import DelegationOrder, DecisionCard

logger = logging.getLogger(__name__)


class Notifier(Protocol):
    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool | None: ...

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None: ...

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> bool | None: ...


class LoggingNotifier:
    """占位实现：只写日志（兜底链路；通道默认不配置推送时使用）。"""

    is_in_app = True
    channel = "log"

    def notify(self, order: DelegationOrder, card: DecisionCard) -> None:
        logger.info("决策卡已生成: order=%s card=#%s %s", order.target, card.id, card.title)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        logger.info("事件被规则拦截: order=%s violations=%s", order.target, violations)

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> None:
        logger.info("出行提醒待发送: order=%s %s", order.target, reminder.get("title"))

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> None:
        logger.info("待付款状态变化待发送: order=%s %s", order.target, info.get("message"))

    def notify_daily_brief(self, user_id: str, brief: dict) -> None:
        logger.info("AI 守候日报待发送: user=%s %s", user_id, brief.get("headline"))

    def notify_ai_watch(self, user_id: str, payload: dict) -> None:
        logger.info("AI 值守提醒待发送: user=%s %s", user_id, payload.get("title"))


class MultiNotifier:
    """按通道尝试广播通知；各通道独立隔离，任一异常不影响后续通道与主链路。"""

    def __init__(self, notifiers: list, *, recorder=None) -> None:
        self._notifiers = list(notifiers)
        self._recorder = recorder
        self.last_results: list[dict] = []

    @staticmethod
    def _external_allowed(order: DelegationOrder) -> bool:
        cond = getattr(order, "conditions", None) or {}
        return str(cond.get("notify_external") or "true").strip().lower() not in (
            "false",
            "0",
            "no",
        )

    @staticmethod
    def _channel_name(notifier) -> str:
        return str(getattr(notifier, "channel", "") or notifier.__class__.__name__.lower())

    def _dispatch(
        self,
        *,
        method: str,
        kind: str,
        user_id: str | None,
        args: tuple,
        order: DelegationOrder | None = None,
    ) -> list[dict]:
        external_allowed = True if order is None else self._external_allowed(order)
        results: list[dict] = []
        for notifier in self._notifiers:
            is_in_app = bool(getattr(notifier, "is_in_app", False))
            if order is not None and not external_allowed and not is_in_app:
                continue
            fn = getattr(notifier, method, None)
            if fn is None:
                continue
            channel = self._channel_name(notifier)
            ok = True
            error: str | None = None
            try:
                outcome = fn(order, *args) if order is not None else fn(*args)
                if outcome is False:
                    ok = False
                    error = "发送返回失败"
            except Exception as exc:  # noqa: BLE001  # 单通道异常不影响其余通道
                logger.exception("通知通道异常（忽略）: method=%s channel=%s", method, channel)
                ok = False
                error = str(exc)[:300] or "发送异常"
            results.append(
                {"channel": channel, "ok": ok, "error": error, "is_in_app": is_in_app}
            )
            if self._recorder is not None:
                try:
                    self._recorder(
                        user_id=user_id,
                        channel=channel,
                        kind=kind,
                        ok=ok,
                        error=error,
                    )
                except Exception:  # noqa: BLE001  # 记录失败不影响通知主链路
                    logger.exception("通知结果记录异常（忽略）: channel=%s", channel)
        self.last_results = results
        return results

    def notify(self, order: DelegationOrder, card: DecisionCard) -> list[dict]:
        return self._dispatch(
            method="notify",
            kind="decision_card",
            user_id=getattr(order, "user_id", None),
            args=(card,),
            order=order,
        )

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> list[dict]:
        return self._dispatch(
            method="notify_blocked",
            kind="blocked",
            user_id=getattr(order, "user_id", None),
            args=(event, violations),
            order=order,
        )

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> list[dict]:
        return self._dispatch(
            method="notify_reminder",
            kind="trip_reminder",
            user_id=getattr(order, "user_id", None),
            args=(reminder,),
            order=order,
        )

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> list[dict]:
        return self._dispatch(
            method="notify_payment_change",
            kind="payment_change",
            user_id=getattr(order, "user_id", None),
            args=(info,),
            order=order,
        )

    def notify_daily_brief(self, user_id: str, brief: dict) -> list[dict]:
        """AI 守候日报：不经过免打扰/外部静默开关（由业务层控制调用时机）。"""
        return self._dispatch(
            method="notify_daily_brief",
            kind="daily_brief",
            user_id=user_id,
            args=(user_id, brief),
            order=None,
        )

    def notify_ai_watch(self, user_id: str, payload: dict) -> list[dict]:
        """AI 值守回合主动提醒（软性价格变化等，不含硬性命中决策卡）。"""
        return self._dispatch(
            method="notify_ai_watch",
            kind="ai_watch",
            user_id=user_id,
            args=(user_id, payload),
            order=None,
        )


__all__ = ["LoggingNotifier", "MultiNotifier", "Notifier"]
