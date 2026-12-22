"""飞书应用机器人主动推送：通过绑定表把决策卡/出行提醒私聊发给已绑定用户。"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import ChannelBinding, DecisionCard, DelegationOrder
from app.services.channel_bot import FeishuClient
from app.services.share_recipients import order_recipient_ids
from app.services.webhook import build_card_message, build_reminder_message

logger = logging.getLogger(__name__)


class FeishuAppNotifier:
    """按 user_id -> 飞书 open_id 绑定关系主动发消息；失败写入 outbox 重试。"""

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

    def _send(self, user_id: str, text: str, *, kind: str) -> bool:
        open_id = self._open_id_for(user_id)
        if not open_id:
            return False
        ok, error = self.send_text(open_id, text)
        if ok:
            return True
        logger.warning("飞书应用主动推送失败（忽略主链路，%s）: %s", kind, error)
        if self._outbox is not None:
            try:
                self._outbox.enqueue(
                    channel="feishu_app",
                    target=open_id,
                    payload={"text": text},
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

    def notify(self, order: DelegationOrder, card: DecisionCard) -> bool:
        payload = build_card_message(order, card)
        text = str((payload.get("text") or {}).get("content") or "")
        sent = False
        for user_id in order_recipient_ids(self._session_factory, order):
            sent = self._send(user_id, text, kind="decision_card") or sent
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
        sent = False
        for user_id in order_recipient_ids(self._session_factory, order):
            sent = self._send(user_id, text, kind="payment_change") or sent
        return sent

    def notify_blocked(self, order: DelegationOrder, event: dict, violations: list[str]) -> None:
        return None

    is_in_app = False


__all__ = ["FeishuAppNotifier"]
