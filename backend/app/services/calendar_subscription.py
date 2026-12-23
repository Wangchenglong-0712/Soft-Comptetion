"""系统日历只读订阅令牌管理：生成 / 状态 / 撤销 / 按 token 解析用户。"""

from __future__ import annotations

import hashlib
import secrets
from datetime import datetime

from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.models import CalendarSubscription
from app.services.clock import now_utc


def hash_calendar_token(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


class CalendarSubscriptionService:
    def __init__(self, session_factory: sessionmaker, *, now_fn=None) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc

    @staticmethod
    def _out(row: CalendarSubscription, *, token: str | None = None) -> dict:
        data = {
            "id": row.id,
            "user_id": row.user_id,
            "label": row.label,
            "created_at": row.created_at.isoformat() if row.created_at else None,
            "last_used_at": row.last_used_at.isoformat() if row.last_used_at else None,
            "path": f"/api/calendar/{token}.ics" if token else None,
        }
        return data

    def create(self, user_id: str, *, label: str = "我的望航行程") -> dict:
        """生成（或轮换）该用户唯一的日历订阅链接；旧令牌立即失效。"""
        token = secrets.token_urlsafe(32)
        digest = hash_calendar_token(token)
        now = self._now_fn()
        with self._session_factory.begin() as session:
            session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            row = CalendarSubscription(
                user_id=user_id,
                token_hash=digest,
                label=str(label or "我的望航行程")[:64],
                created_at=now,
            )
            session.add(row)
            session.flush()
            data = self._out(row, token=token)
        data["token"] = token
        # 与 status() 契约一致：生成后即处于启用状态，前端无需再请求状态即可显示撤销/重新生成。
        data["active"] = True
        return data

    def status(self, user_id: str) -> dict:
        with self._session_factory() as session:
            row = session.scalars(
                select(CalendarSubscription).where(CalendarSubscription.user_id == user_id)
            ).first()
            if row is None:
                return {"active": False, "label": None, "created_at": None, "last_used_at": None}
            data = self._out(row)
            data["active"] = True
            return data

    def revoke(self, user_id: str) -> bool:
        with self._session_factory.begin() as session:
            result = session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id == user_id)
                .execution_options(synchronize_session=False)
            )
            return bool(result.rowcount)

    def resolve(self, token: str, *, touch: bool = True) -> str | None:
        """按只读令牌解析 user_id；无效/已撤销/格式异常返回 None。"""
        raw = str(token or "").strip()
        if len(raw) < 20 or len(raw) > 128:
            return None
        digest = hash_calendar_token(raw)
        with self._session_factory.begin() as session:
            row = session.scalars(
                select(CalendarSubscription).where(CalendarSubscription.token_hash == digest)
            ).first()
            if row is None:
                return None
            if touch:
                row.last_used_at = self._now_fn()
            return row.user_id

    def revoke_all_for_users(self, user_ids: list[str], session=None) -> int:
        """供数据删除/演示清理在同一事务内调用。"""
        ids = sorted({str(uid) for uid in user_ids if str(uid).strip()})
        if not ids:
            return 0
        if session is not None:
            result = session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            return int(result.rowcount or 0)
        with self._session_factory.begin() as own_session:
            result = own_session.execute(
                delete(CalendarSubscription)
                .where(CalendarSubscription.user_id.in_(ids))
                .execution_options(synchronize_session=False)
            )
            return int(result.rowcount or 0)


__all__ = ["CalendarSubscriptionService", "hash_calendar_token"]
