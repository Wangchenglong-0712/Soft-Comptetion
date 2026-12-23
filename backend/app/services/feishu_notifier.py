"""飞书应用机器人主动推送：通过绑定表把决策卡/出行提醒私聊发给已绑定用户。"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import ChannelBinding, DecisionCard, DelegationOrder
from app.services.channel_bot import FeishuClient
from app.engines.executor import ExecutionError
from app.services.share_recipients import order_recipient_ids
from app.services.webhook import build_card_message, build_reminder_message

logger = logging.getLogger(__name__)


def _button(label: str, action: str, *, order_id: int, card_id: int | None = None, primary: bool = False) -> dict:
    value: dict = {"action": action, "order_id": order_id}
    if card_id is not None:
        value["card_id"] = card_id
    return {
        "tag": "button",
        "text": {"tag": "plain_text", "content": label},
        "type": "primary" if primary else "default",
        "value": value,
    }


def build_decision_card_interactive(order: DelegationOrder, card: DecisionCard) -> dict:
    """飞书交互卡片：正文复用确定性卡片文案 + 确认/拒绝按钮（仍需用户点击，不自动下单）。"""
    payload = build_card_message(order, card)
    text = str((payload.get("text") or {}).get("content") or "")
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": f"【望航】蹲到了：{card.title}"[:120]},
            "template": "blue",
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": text[:1800]}},
            {
                "tag": "action",
                "actions": [
                    _button(
                        "同意购买",
                        "card_confirm",
                        order_id=order.id,
                        card_id=card.id,
                        primary=True,
                    ),
                    _button("不要了", "card_reject", order_id=order.id, card_id=card.id),
                ],
            },
        ],
    }


def build_payment_interactive(order: DelegationOrder, info: dict) -> dict:
    text = (
        f"【望航 · 待付款提醒】{order.target}\n"
        f"{info.get('message') or '报价状态有变化，请打开望航查看'}"
    )
    return {
        "config": {"wide_screen_mode": True},
        "header": {
            "title": {"tag": "plain_text", "content": "望航 · 待付款提醒"},
            "template": "orange",
        },
        "elements": [
            {"tag": "div", "text": {"tag": "lark_md", "content": text[:1800]}},
            {
                "tag": "action",
                "actions": [
                    _button("我已经付好了", "payment_confirm", order_id=order.id, primary=True),
                    _button("没付，继续盯", "payment_abandon", order_id=order.id),
                ],
            },
        ],
    }


class FeishuAppNotifier:
    """按 user_id -> 飞书 open_id 绑定关系主动发消息；失败写入 outbox 重试。"""

    channel = "feishu_app"

    def __init__(
        self,
        session_factory: sessionmaker,
        client: FeishuClient,
        *,
        outbox=None,
        max_attempts: int = 5,
        retry_base_seconds: float = 30.0,
    ) -> None:
        self._session_factory = session_factory
        self._client = client
        self._outbox = outbox
        self._max_attempts = max(1, int(max_attempts))
        self._retry_base_seconds = max(1.0, float(retry_base_seconds))

    def _open_id_for(self, user_id: str) -> str | None:
        with self._session_factory() as session:
            row = session.scalars(
                select(ChannelBinding).where(
                    ChannelBinding.channel == "feishu",
                    ChannelBinding.user_id == user_id,
                )
            ).first()
            return row.external_id if row is not None else None

    def send_text(self, open_id: str, text: str) -> tuple[bool, str | None]:
        result = self._client.send_text(open_id, text)
        if result.get("sent"):
            return True, None
        return False, str(result.get("reason") or "飞书发送失败")

    def send_test(self, user_id: str) -> tuple[bool, str | None]:
        open_id = self._open_id_for(user_id)
        if not open_id:
            return False, "当前身份未绑定飞书应用"
        return self.send_text(open_id, "望航 · 通知通道测试：飞书应用消息链路可用。")

    def _send(
        self, user_id: str, text: str, *, kind: str, card: dict | None = None
    ) -> bool:
        open_id = self._open_id_for(user_id)
        if not open_id:
            return False
        if card is not None and hasattr(self._client, "send_card"):
            result = self._client.send_card(open_id, card)
            ok = bool(result.get("sent"))
            error = None if ok else str(result.get("reason") or "飞书卡片发送失败")
        else:
            ok, error = self.send_text(open_id, text)
        if ok:
            return True
        logger.warning("飞书应用主动推送失败（忽略主链路，%s）: %s", kind, error)
        if self._outbox is not None:
            try:
                payload = {"text": text}
                if card is not None:
                    payload = {"text": text, "card": card}
                self._outbox.enqueue(
                    channel="feishu_app",
                    target=open_id,
                    payload=payload,
                    kind=kind,
                    error=error,
                    attempts=1,
                    max_attempts=self._max_attempts,
                    retry_base_seconds=self._retry_base_seconds,
                    user_id=user_id,
                )
            except Exception:  # noqa: BLE001
                logger.exception("飞书应用失败记录写入 outbox 异常（忽略）")
        return False

    def send_payload(self, open_id: str, payload: dict) -> tuple[bool, str | None]:
        """outbox 重试发送：交互卡片优先，缺卡时退回文本。"""
        card = payload.get("card") if isinstance(payload, dict) else None
        if card and hasattr(self._client, "send_card"):
            result = self._client.send_card(open_id, card)
        else:
            text = str((payload or {}).get("text") or "")
            result = self._client.send_text(open_id, text)
        if result.get("sent"):
            return True, None
        return False, str(result.get("reason") or "飞书发送失败")

    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool:
        payload = build_card_message(order, card)
        text = str((payload.get("text") or {}).get("content") or "")
        interactive = build_decision_card_interactive(order, card)
        sent = False
        for user_id in order_recipient_ids(self._session_factory, order):
            sent = self._send(user_id, text, kind="decision_card", card=interactive) or sent
        return sent

    def notify_reminder(self, order: DelegationOrder, reminder: dict) -> bool:
        payload = build_reminder_message(order, reminder)
        text = str((payload.get("text") or {}).get("content") or "")
        sent = False
        for user_id in order_recipient_ids(self._session_factory, order):
            sent = self._send(user_id, text, kind="trip_reminder") or sent
        return sent

    def notify_payment_change(self, order: DelegationOrder, info: dict) -> bool:
        text = f"【望航 · 待付款提醒】{order.target}\n{info.get('message') or '报价状态有变化，请打开望航查看'}"
        interactive = build_payment_interactive(order, info)
        sent = False
        for user_id in order_recipient_ids(self._session_factory, order):
            sent = (
                self._send(user_id, text, kind="payment_change", card=interactive) or sent
            )
        return sent

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        return None

    def notify_daily_brief(self, user_id: str, brief: dict) -> bool:
        lines = [f"【望航 · {brief.get('headline') or '今日守候简报'}】", str(brief.get("summary") or "")]
        for item in (brief.get("orders") or [])[:5]:
            note = item.get("ai_note") or item.get("suggestion")
            if note:
                lines.append(f"· #{item.get('order_id')} {item.get('target')}：{note}")
        suggestions = brief.get("suggestions") or []
        if suggestions:
            lines.append("建议：" + "；".join(str(s) for s in suggestions[:3]))
        lines.append("（AI 只给建议，关键操作需你本人确认；不代付、不自动下单）")
        return self._send(user_id, "\n".join(lines), kind="daily_brief")

    is_in_app = False


__all__ = ["FeishuAppNotifier"]
