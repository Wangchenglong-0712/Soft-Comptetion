"""用户级 AI 数据边界开关：允许用户关闭云端大模型（仅本地模型/规划器/规则）。"""

from __future__ import annotations

from sqlalchemy.orm import sessionmaker

from app.models import UserAISetting
from app.services.clock import now_utc


class AIPolicyService:
    def __init__(self, session_factory: sessionmaker, *, now_fn=None) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc

    def get(self, user_id: str) -> dict:
        with self._session_factory() as session:
            row = session.get(UserAISetting, user_id)
            enabled = True if row is None else bool(row.cloud_ai_enabled)
            updated_at = row.updated_at.isoformat() if row is not None and row.updated_at else None
        return {
            "user_id": user_id,
            "cloud_ai_enabled": enabled,
            "updated_at": updated_at,
            "policy": "cloud_allowed" if enabled else "local_only",
        }

    def set(self, user_id: str, *, cloud_ai_enabled: bool) -> dict:
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(UserAISetting, user_id)
            if row is None:
                row = UserAISetting(
                    user_id=user_id,
                    cloud_ai_enabled=bool(cloud_ai_enabled),
                    updated_at=now,
                )
                session.add(row)
            else:
                row.cloud_ai_enabled = bool(cloud_ai_enabled)
                row.updated_at = now
        return self.get(user_id)

    def cloud_allowed(self, user_id: str | None) -> bool:
        """未登录/未设置时默认允许；用户显式关闭后返回 False。"""
        if not user_id:
            return True
        with self._session_factory() as session:
            row = session.get(UserAISetting, user_id)
            return True if row is None else bool(row.cloud_ai_enabled)


def cloud_allowed_for(policy, user_id: str | None) -> bool:
    if policy is None:
        return True
    try:
        return bool(policy.cloud_allowed(user_id))
    except Exception:  # noqa: BLE001  # 策略读取失败时 fail-closed，避免绕过用户“仅本地 AI”设置
        return False


__all__ = ["AIPolicyService", "cloud_allowed_for"]
