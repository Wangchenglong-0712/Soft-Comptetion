"""可选的真实推送通道：配置 NOTIFY_WEBHOOK_URL 后，决策卡与出行提醒会 POST 到群机器人/自建网关。

请求体采用企业微信/钉钉/飞书群机器人通用的 {"msgtype": "text", "text": {"content": ...}} 结构，
并附带 wait4you 结构化字段，方便自建网关二次分发（如 Bark / 短信 / App Push）。
任何失败只记日志，绝不影响主链路。
"""

from __future__ import annotations

import logging

import httpx

from app.models import DecisionCard, DelegationOrder
from app.services.clock import utc_to_local

logger = logging.getLogger(__name__)


def build_card_message(order: DelegationOrder, card: DecisionCard) -> dict:
    deadline = utc_to_local(card.deadline_at).strftime("%H:%M")
    lines = [
        f"【替你等】蹲到了：{card.title}",
        f"¥{card.price} × {card.quantity} 张，共 ¥{card.price * card.quantity}",
        f"请在 {deadline} 前到「替你等」里确认（不确认不会下单）",
    ]
    if card.reasons:
        lines.append("理由：" + "；".join(str(r) for r in card.reasons[:3]))
    content = "\n".join(lines)
    return {
        "msgtype": "text",
        "text": {"content": content},
        "wait4you": {
            "event": "decision_card",
            "order_id": order.id,
            "card_id": card.id,
            "user_id": order.user_id,
            "title": card.title,
            "price": card.price,
            "quantity": card.quantity,
            "deadline_local": deadline,
        },
    }


def build_reminder_message(order: DelegationOrder, reminder: dict) -> dict:
    """出行提醒（订票成功/出发前一天/出发当天）的群机器人文本消息。"""
    title = str(reminder.get("title") or "出行提醒")
    body = str(reminder.get("body") or "")
    content = f"【替你等 · 提醒助手】{title}\n{body}" if body else f"【替你等 · 提醒助手】{title}"
    return {
        "msgtype": "text",
        "text": {"content": content},
        "wait4you": {
            "event": "trip_reminder",
            "order_id": order.id,
            "user_id": order.user_id,
            "stage": reminder.get("stage"),
            "trip_date": reminder.get("trip_date"),
            "title": title,
            "total": reminder.get("total"),
            "done": reminder.get("done"),
        },
    }


class WebhookNotifier:
    """把决策卡与出行提醒推送到 NOTIFY_WEBHOOK_URL（不推拦截/内部事件）。"""

    def __init__(self, url: str, *, http: httpx.Client | None = None, timeout: float = 3.0) -> None:
        self._url = url
        self._http = http or httpx.Client(timeout=timeout)

    def _post(self, payload: dict) -> bool:
        try:
            response = self._http.post(self._url, json=payload)
            response.raise_for_status()
            return True
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("Webhook 推送失败（忽略，不影响站内通知）: %s", exc)
            return False

    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool:
        return self._post(build_card_message(order, card))

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> bool:
        return self._post(build_reminder_message(order, reminder))

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        """拦截审计只留在站内，不外发。"""
        return None
