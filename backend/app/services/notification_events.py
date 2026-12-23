"""通知通道投递结果事件服务：记录、最近结果聚合、清理与数据主权联动。"""

from __future__ import annotations

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.models import NotificationChannelEvent
from app.services.clock import now_utc, utc_to_local


class NotificationEventService:
    def __init__(self, session_factory: sessionmaker, *, now_fn=None) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc

    def record(
        self,
        *,
        user_id: str | None,
        channel: str,
        kind: str,
        ok: bool,
        error: str | None = None,
    ) -> int | None:
        uid = str(user_id or "").strip()[:64]
        if not uid:
            return None
        try:
            with self._session_factory.begin() as session:
                row = NotificationChannelEvent(
                    user_id=uid,
                    channel=str(channel or "unknown")[:32],
                    kind=str(kind or "decision_card")[:32],
                    ok=bool(ok),
                    error=(str(error)[:300] if error else None),
                    created_at=self._now_fn(),
                )
                session.add(row)
                session.flush()
                return row.id
        except Exception:  # noqa: BLE001  # 记录失败不影响通知主链路
            return None

    @staticmethod
    def _out(row: NotificationChannelEvent) -> dict:
        return {
            "id": row.id,
            "channel": row.channel,
            "kind": row.kind,
            "ok": bool(row.ok),
            "error": row.error,
            "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
            if row.created_at
            else None,
        }

    def recent_for_user(self, user_id: str, *, limit: int = 30) -> list[dict]:
        cap = max(1, min(int(limit or 30), 100))
        with self._session_factory() as session:
            rows = session.scalars(
                select(NotificationChannelEvent)
                .where(NotificationChannelEvent.user_id == user_id)
                .order_by(NotificationChannelEvent.id.desc())
                .limit(cap)
            ).all()
        return [self._out(row) for row in rows]

    def latest_by_channel(self, user_id: str) -> dict[str, dict]:
        """返回每个 channel 最近一条投递结果。"""
        with self._session_factory() as session:
            rows = session.scalars(
                select(NotificationChannelEvent)
                .where(NotificationChannelEvent.user_id == user_id)
                .order_by(NotificationChannelEvent.id.desc())
                .limit(200)
            ).all()
        latest: dict[str, dict] = {}
        for row in rows:
            if row.channel not in latest:
                latest[row.channel] = self._out(row)
        return latest

    def prune_older_than(self, cutoff) -> int:
        with self._session_factory.begin() as session:
            result = session.execute(
                delete(NotificationChannelEvent)
                .where(NotificationChannelEvent.created_at < cutoff)
                .execution_options(synchronize_session=False)
            )
            return int(result.rowcount or 0)


__all__ = ["NotificationEventService"]
