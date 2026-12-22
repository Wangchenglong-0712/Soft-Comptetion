"""通知投递 outbox 服务：失败持久化 + 指数退避重试 + 管理员可观测。

设计：
- 发送通道（Webhook / 飞书应用消息）先即时尝试；失败时写入 notification_deliveries；
- 清扫器每轮调用 retry_due()，只重试到期的 pending 记录；成功标记 sent，超过 max_attempts 标记 dead；
- 不阻塞主业务链路，所有异常只记录，不向外抛；
- 管理员可通过 /api/ops/outbox 查看状态与手动触发重试。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.models import NotificationDelivery
from app.services.clock import now_utc, utc_to_local

logger = logging.getLogger(__name__)

Sender = Callable[[str, dict], tuple[bool, str | None]]


class OutboxService:
    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        now_fn: Callable[[], datetime] | None = None,
        base_backoff_seconds: float = 30.0,
        max_backoff_seconds: float = 3600.0,
        default_max_attempts: int = 5,
    ) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc
        self._base_backoff = max(1.0, float(base_backoff_seconds))
        self._max_backoff = max(self._base_backoff, float(max_backoff_seconds))
        self._default_max_attempts = max(1, int(default_max_attempts))

    def enqueue(
        self,
        *,
        channel: str,
        target: str,
        payload: dict,
        kind: str = "decision_card",
        error: str | None = None,
        attempts: int = 1,
        max_attempts: int | None = None,
        retry_base_seconds: float | None = None,
        user_id: str | None = None,
    ) -> int:
        now = self._now_fn()
        limit = max(1, int(max_attempts or self._default_max_attempts))
        base = max(1.0, float(retry_base_seconds or self._base_backoff))
        exponent = max(0, int(attempts) - 1)
        delay = min(self._max_backoff, base * (2 ** min(exponent, 10)))
        status = "dead" if attempts >= limit else "pending"
        with self._session_factory.begin() as session:
            row = NotificationDelivery(
                user_id=(str(user_id)[:64] if user_id else None),
                channel=channel,
                kind=kind,
                target=target,
                payload=payload or {},
                status=status,
                attempts=attempts,
                max_attempts=limit,
                next_attempt_at=now + timedelta(seconds=delay) if status == "pending" else None,
                last_attempt_at=now,
                last_error=(error or "")[:500] or None,
                created_at=now,
                updated_at=now,
            )
            session.add(row)
            session.flush()
            return row.id

    def _backoff_seconds(self, attempts: int) -> float:
        exponent = max(0, int(attempts) - 1)
        return min(self._max_backoff, self._base_backoff * (2 ** min(exponent, 10)))

    def due_ids(self, limit: int = 20) -> list[int]:
        now = self._now_fn()
        with self._session_factory() as session:
            rows = session.scalars(
                select(NotificationDelivery.id)
                .where(
                    NotificationDelivery.status == "pending",
                    NotificationDelivery.next_attempt_at.is_not(None),
                    NotificationDelivery.next_attempt_at <= now,
                )
                .order_by(NotificationDelivery.next_attempt_at.asc(), NotificationDelivery.id.asc())
                .limit(max(1, int(limit)))
            ).all()
        return [int(item) for item in rows]

    def get_delivery(self, delivery_id: int) -> dict | None:
        with self._session_factory() as session:
            row = session.get(NotificationDelivery, delivery_id)
            if row is None:
                return None
            return {
                "id": row.id,
                "user_id": row.user_id,
                "channel": row.channel,
                "kind": row.kind,
                "target": row.target,
                "payload": row.payload or {},
                "status": row.status,
                "attempts": row.attempts,
                "max_attempts": row.max_attempts,
                "next_attempt_at": row.next_attempt_at,
                "last_attempt_at": row.last_attempt_at,
                "sent_at": row.sent_at,
                "last_error": row.last_error,
                "created_at": row.created_at,
                "updated_at": row.updated_at,
            }

    def mark_sent(self, delivery_id: int) -> None:
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(NotificationDelivery, delivery_id)
            if row is None:
                return
            row.status = "sent"
            row.attempts = int(row.attempts or 0) + 1
            row.last_attempt_at = now
            row.sent_at = now
            row.next_attempt_at = None
            row.last_error = None
            row.updated_at = now

    def mark_failed(self, delivery_id: int, error: str) -> None:
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(NotificationDelivery, delivery_id)
            if row is None:
                return
            row.attempts = int(row.attempts or 0) + 1
            row.last_attempt_at = now
            row.last_error = (error or "发送失败")[:500]
            row.updated_at = now
            if row.attempts >= int(row.max_attempts or self._default_max_attempts):
                row.status = "dead"
                row.next_attempt_at = None
            else:
                row.status = "pending"
                row.next_attempt_at = now + timedelta(seconds=self._backoff_seconds(row.attempts))

    def retry_due(self, senders: dict[str, Sender], limit: int = 20) -> dict[str, int]:
        """重试到期记录；senders 按 channel 注册发送函数。返回本轮统计。"""
        stats = {"checked": 0, "sent": 0, "failed": 0, "skipped": 0}
        for delivery_id in self.due_ids(limit=limit):
            row = self.get_delivery(delivery_id)
            if row is None:
                continue
            stats["checked"] += 1
            sender = senders.get(row["channel"])
            if sender is None:
                stats["skipped"] += 1
                continue
            try:
                ok, error = sender(row["target"], row["payload"])
            except Exception as exc:  # noqa: BLE001  # 单个通道异常不影响其他投递
                ok, error = False, str(exc)[:500]
            if ok:
                self.mark_sent(delivery_id)
                stats["sent"] += 1
            else:
                self.mark_failed(delivery_id, error or "发送失败")
                stats["failed"] += 1
        return stats

    def list_deliveries(self, *, limit: int = 50, status: str | None = None) -> list[dict]:
        limit = max(1, min(int(limit), 200))
        stmt = select(NotificationDelivery).order_by(NotificationDelivery.id.desc()).limit(limit)
        if status:
            stmt = stmt.where(NotificationDelivery.status == status)
        with self._session_factory() as session:
            rows = session.scalars(stmt).all()
            return [
                {
                    "id": row.id,
                    "channel": row.channel,
                    "kind": row.kind,
                    "target": row.target,
                    "payload": row.payload or {},
                    "status": row.status,
                    "attempts": row.attempts,
                    "max_attempts": row.max_attempts,
                    "next_attempt_at_local": utc_to_local(row.next_attempt_at).strftime("%m-%d %H:%M")
                    if row.next_attempt_at
                    else None,
                    "last_attempt_at_local": utc_to_local(row.last_attempt_at).strftime("%m-%d %H:%M")
                    if row.last_attempt_at
                    else None,
                    "sent_at_local": utc_to_local(row.sent_at).strftime("%m-%d %H:%M")
                    if row.sent_at
                    else None,
                    "last_error": row.last_error,
                    "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
                    if row.created_at
                    else None,
                }
                for row in rows
            ]

    def stats(self) -> dict:
        with self._session_factory() as session:
            counts = dict(
                session.execute(
                    select(NotificationDelivery.status, func.count())
                    .group_by(NotificationDelivery.status)
                ).all()
            )
        return {
            "pending": int(counts.get("pending", 0)),
            "sent": int(counts.get("sent", 0)),
            "dead": int(counts.get("dead", 0)),
            "total": int(sum(int(v) for v in counts.values())),
        }

    def prune_sent(self, older_than_days: int = 7) -> int:
        """清理已发送/死信的历史记录，避免 outbox 无限增长。"""
        cutoff = self._now_fn() - timedelta(days=max(1, int(older_than_days)))
        with self._session_factory.begin() as session:
            rows = session.scalars(
                select(NotificationDelivery).where(
                    NotificationDelivery.status.in_(["sent", "dead"]),
                    NotificationDelivery.updated_at < cutoff,
                )
            ).all()
            for row in rows:
                session.delete(row)
            return len(rows)


__all__ = ["OutboxService", "Sender"]
