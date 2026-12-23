"""国内常用通知通道适配：企业微信群机器人 / 钉钉群机器人 / Bark（iOS）。

背景：Web Push 在部分国内安卓浏览器与未安装到主屏的 iOS 上可达性不稳定，飞书又需要
逐个用户绑定。群机器人 / Bark 是用户自己持有的固定推送地址，可作为可靠的补充通道：

- 企业微信机器人：POST ``{"msgtype": "text", "text": {"content": ...}}``；
- 钉钉机器人：POST ``{"msgtype": "text", "text": {"content": ...}}``；
- Bark（iOS）：POST 用户提供的 Bark 推送地址，JSON ``{"title", "body", "group"}``；
- 首次失败按既有 outbox 指数退避重试，不阻塞主业务链路；
- 提供 ``send_test()`` 供用户端「通知通道自检」逐通道返回结果。
"""

from __future__ import annotations

import logging

import httpx

from app.models import DecisionCard, DelegationOrder
from app.services.webhook import build_card_message, build_reminder_message

logger = logging.getLogger(__name__)


def _plain_bot_payload(text: str) -> dict:
    """企业微信/钉钉通用的文本机器人协议载荷（严格两字段，避免未知字段被拒）。"""
    return {"msgtype": "text", "text": {"content": text}}


class _ExtraChannelNotifier:
    """通用补通道基类：负责 HTTP 投递、失败入 outbox 与统一文案装配。"""

    channel = "extra"
    is_in_app = False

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
        self._outbox = outbox
        self._max_attempts = max(1, int(max_attempts))
        self._retry_base_seconds = max(1.0, float(retry_base_seconds))

    def _format(self, title: str, body: str) -> dict:
        raise NotImplementedError

    def send_raw(self, target: str, payload: dict) -> tuple[bool, str | None]:
        """outbox 重试入口：payload 已是该通道协议格式。"""
        try:
            response = self._http.post(target, json=payload)
            response.raise_for_status()
            return True, None
        except (httpx.HTTPError, ValueError) as exc:
            return False, str(exc)[:500]

    def _post(
        self,
        title: str,
        body: str,
        *,
        kind: str,
        user_id: str | None = None,
        enqueue: bool = True,
    ) -> bool:
        payload = self._format(title, body)
        ok, error = self.send_raw(self._url, payload)
        if ok:
            return True
        logger.warning("%s 通知失败（不影响主链路，kind=%s）：%s", self.channel, kind, error)
        if enqueue and self._outbox is not None:
            try:
                self._outbox.enqueue(
                    channel=self.channel,
                    target=self._url,
                    payload=payload,
                    kind=kind,
                    error=error,
                    attempts=1,
                    max_attempts=self._max_attempts,
                    retry_base_seconds=self._retry_base_seconds,
                    user_id=user_id,
                )
            except Exception:  # noqa: BLE001  # outbox 异常也不影响主链路
                logger.exception("%s 失败记录写入 outbox 异常（忽略）", self.channel)
        return False

    # ---- Notifier 协议 ----

    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool:
        content = str(((build_card_message(order, card).get("text") or {}).get("content")) or "")
        title = f"望航 · 决策卡：{card.title}"[:60]
        return self._post(title, content, kind="decision_card", user_id=order.user_id)

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        return None

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> bool:
        content = str(
            ((build_reminder_message(order, reminder).get("text") or {}).get("content")) or ""
        )
        return self._post(
            "望航 · 出行提醒", content, kind="trip_reminder", user_id=order.user_id
        )

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> bool:
        message = str(info.get("message") or "待付款报价/余票/官方链接有变化，请打开查看")
        text = f"望航提醒 · 待付款变化：{order.target}\n{message}"
        return self._post(
            f"望航 · 待付款变化：{order.target}", text, kind="payment_change", user_id=order.user_id
        )

    def notify_daily_brief(self, user_id: str, brief: dict) -> bool:
        headline = str(brief.get("headline") or "今日守候简报")
        summary = str(brief.get("summary") or "")
        text = f"{headline}\n{summary}".strip()
        return self._post(
            "望航 · 今日守候简报", text, kind="daily_brief", user_id=user_id
        )

    def send_test(self) -> tuple[bool, str | None]:
        """直接发送测试消息（不写 outbox），返回真实投递结果。"""
        payload = self._format("望航 · 通知通道测试", "这条测试消息说明通知链路可用。")
        return self.send_raw(self._url, payload)


class WeComNotifier(_ExtraChannelNotifier):
    """企业微信群机器人通道。"""

    channel = "wecom"

    def _format(self, title: str, body: str) -> dict:
        content = body if body.startswith("望航") else f"{title}\n{body}"
        return _plain_bot_payload(content)


class DingTalkNotifier(_ExtraChannelNotifier):
    """钉钉群机器人通道。"""

    channel = "dingtalk"

    def _format(self, title: str, body: str) -> dict:
        content = body if body.startswith("望航") else f"{title}\n{body}"
        return _plain_bot_payload(content)


class BarkNotifier(_ExtraChannelNotifier):
    """Bark（iOS 推送到系统通知）通道。"""

    channel = "bark"

    def _format(self, title: str, body: str) -> dict:
        return {"title": title, "body": body, "group": "wingwatch"}


__all__ = ["BarkNotifier", "DingTalkNotifier", "WeComNotifier"]
