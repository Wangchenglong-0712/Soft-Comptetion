"""可选的真实推送通道：配置 NOTIFY_WEBHOOK_URL 后，决策卡与出行提醒会 POST 到群机器人/自建网关。

- 默认请求体采用企业微信/钉钉群机器人格式 {"msgtype": "text", "text": {"content": ...}}，
  并附带 wingwatch 结构化字段，方便自建网关二次分发（如 Bark / 短信 / App Push）；
- 自动识别飞书/Lark 群机器人地址（open.feishu.cn / open.larksuite.com 的 /open-apis/bot/v2/hook/），
  自动转换为飞书格式 {"msg_type": "text", "content": {"text": ...}}；
- 飞书应用机器人（交互卡片回调/对话式委托）属于下一阶段交互入口扩展，见项目计划书。
任何失败只记日志，绝不影响主链路。
"""

from __future__ import annotations

import logging

import httpx

from app.models import DecisionCard, DelegationOrder
from app.services.clock import utc_to_local

logger = logging.getLogger(__name__)

_FEISHU_HOSTS = ("open.feishu.cn", "open.larksuite.com")
_FEISHU_HOOK_PATH = "/open-apis/bot/v2/hook/"


def is_feishu_webhook(url: str) -> bool:
    """判断是否飞书 / Lark 群机器人 Webhook 地址。"""
    low = str(url or "").lower()
    return any(host in low for host in _FEISHU_HOSTS) and _FEISHU_HOOK_PATH in low


def build_feishu_text_message(content: str) -> dict:
    """飞书自定义机器人文本消息格式（与企微/钉钉的 msgtype/text 结构不同）。"""
    return {"msg_type": "text", "content": {"text": content}}


def build_card_message(order: DelegationOrder, card: DecisionCard) -> dict:
    deadline = utc_to_local(card.deadline_at).strftime("%H:%M")
    if card.ticket_price is not None:
        # 真实航班：price 为含税估算价，同时给出票面价与基建燃油明细
        price_line = (
            f"含税估算 ¥{card.price} × {card.quantity} 张，共 ¥{card.price * card.quantity}"
            f"（票面价 ¥{card.ticket_price} + 机场建设费 ¥{card.airport_fee or 0}"
            f" + 燃油附加费 ¥{card.fuel_surcharge or 0}/人）"
        )
    else:
        price_line = f"¥{card.price} × {card.quantity} 张，共 ¥{card.price * card.quantity}"
    lines = [
        f"【望航】蹲到了：{card.title}",
        price_line,
        f"请在 {deadline} 前到「望航」里确认（不确认不会下单）",
    ]
    if card.reasons:
        lines.append("理由：" + "；".join(str(r) for r in card.reasons[:3]))
    content = "\n".join(lines)
    structured = {
        "event": "decision_card",
        "order_id": order.id,
        "card_id": card.id,
        "user_id": order.user_id,
        "title": card.title,
        "price": card.price,
        "quantity": card.quantity,
        "deadline_local": deadline,
    }
    if card.ticket_price is not None:
        structured["ticket_price"] = card.ticket_price
        structured["airport_fee"] = card.airport_fee
        structured["fuel_surcharge"] = card.fuel_surcharge
    return {
        "msgtype": "text",
        "text": {"content": content},
        "wingwatch": structured,
    }


def build_reminder_message(order: DelegationOrder, reminder: dict) -> dict:
    """出行提醒（订票成功/出发前一天/出发当天）的群机器人文本消息。"""
    title = str(reminder.get("title") or "出行提醒")
    body = str(reminder.get("body") or "")
    content = f"【望航 · 提醒助手】{title}\n{body}" if body else f"【望航 · 提醒助手】{title}"
    return {
        "msgtype": "text",
        "text": {"content": content},
        "wingwatch": {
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
    """把决策卡与出行提醒推送到 NOTIFY_WEBHOOK_URL（不推拦截/内部事件）。

    支持企业微信/钉钉/自建网关（默认格式）与飞书/Lark 群机器人（按 URL 自动转换格式）。
    配置 outbox 后：首次发送失败会持久化，由清扫器按指数退避重试，避免通知静默丢失。
    """

    def __init__(
        self,
        url: str,
        *,
        http: httpx.Client | None = None,
        timeout: float = 3.0,
        outbox=None,
        max_attempts: int = 5,
        retry_base_seconds: float = 30.0,
    ) -> None:
        self._url = url
        self._http = http or httpx.Client(timeout=timeout)
        self._feishu = is_feishu_webhook(url)
        self._outbox = outbox
        self._max_attempts = max(1, int(max_attempts))
        self._retry_base_seconds = max(1.0, float(retry_base_seconds))

    def _format_payload(self, payload: dict) -> dict:
        if not self._feishu:
            return payload
        content = str(((payload.get("text") or {}).get("content")) or "")
        return build_feishu_text_message(content)

    def send_raw(self, target: str, payload: dict) -> tuple[bool, str | None]:
        """按已格式化的最终协议体直接投递（outbox 重试使用）。"""
        try:
            response = self._http.post(target, json=payload)
            response.raise_for_status()
            return True, None
        except (httpx.HTTPError, ValueError) as exc:
            return False, str(exc)[:500]

    def send_test(self) -> tuple[bool, str | None]:
        """发送一条测试消息；不写 outbox，直接返回结果供「通知通道自检」展示。"""
        payload = {
            "msgtype": "text",
            "text": {"content": "望航 · 通知通道测试：群机器人链路可用。"},
            "wingwatch": {"event": "channel_test"},
        }
        return self.send_raw(self._url, self._format_payload(payload))

    def _post(
        self, payload: dict, *, kind: str = "decision_card", user_id: str | None = None
    ) -> bool:
        formatted = self._format_payload(payload)
        ok, error = self.send_raw(self._url, formatted)
        if ok:
            return True
        logger.warning("Webhook 推送失败（忽略主链路，%s）: %s", kind, error)
        if self._outbox is not None:
            try:
                self._outbox.enqueue(
                    channel="webhook",
                    target=self._url,
                    payload=formatted,
                    kind=kind,
                    error=error,
                    attempts=1,
                    max_attempts=self._max_attempts,
                    retry_base_seconds=self._retry_base_seconds,
                    user_id=user_id,
                )
            except Exception:  # noqa: BLE001  # outbox 异常也不影响主链路
                logger.exception("Webhook 失败记录写入 outbox 异常（忽略）")
        return False

    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool:
        return self._post(
            build_card_message(order, card), kind="decision_card", user_id=order.user_id
        )

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> bool:
        return self._post(
            build_reminder_message(order, reminder), kind="trip_reminder", user_id=order.user_id
        )

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> bool:
        text = f"【望航 · 待付款提醒】{order.target}\n{info.get('message') or '报价状态有变化，请打开望航查看'}"
        payload = {
            "msgtype": "text",
            "text": {"content": text},
            "wingwatch": {
                "event": "payment_change",
                "order_id": order.id,
                "user_id": order.user_id,
                "kind": info.get("kind"),
                "new_price": info.get("new_price"),
                "old_price": info.get("old_price"),
            },
        }
        return self._post(payload, kind="payment_change", user_id=order.user_id)

    is_in_app = False
    channel = "webhook"

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        """拦截审计只留在站内，不外发。"""
        return None

    def send_source_alert(self, alert: dict) -> bool:
        """管理员专用数据源告警（熔断/恢复）：仅在配置了 SOURCE_HEALTH_ALERT_WEBHOOK_URL 时调用。"""
        message = str(alert.get("message") or "数据源状态异常")
        payload = {
            "msgtype": "text",
            "text": {"content": f"【望航 · 数据源告警】{message}"},
            "wingwatch": {
                "event": "source_health",
                "alert_event": alert.get("event"),
                "source": alert.get("source"),
                "occurred_at": alert.get("occurred_at"),
                "health": alert.get("health"),
            },
        }
        return self._post(payload, kind="source_alert")
