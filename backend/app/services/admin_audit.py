"""管理员操作归属审计：记录具名管理员（或主管理员）的写操作，便于多人运维追溯。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import AdminActionLog
from app.services.clock import now_utc, utc_to_local


class AdminAuditService:
    """记录/查询具名管理员的操作归属（只存方法与路径，不存请求体/查询串/密钥）。"""

    def __init__(self, session_factory: sessionmaker, *, now_fn=None) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc

    def log(self, *, actor: str, method: str, path: str, status_code: int) -> int:
        with self._session_factory.begin() as session:
            row = AdminActionLog(
                actor=str(actor or "admin")[:32],
                method=str(method or "")[:8],
                path=str(path or "")[:256],
                status_code=int(status_code),
                created_at=self._now_fn(),
            )
            session.add(row)
            session.flush()
            return row.id

    def list_recent(self, *, limit: int = 50) -> list[dict]:
        cap = max(1, min(int(limit or 50), 200))
        with self._session_factory() as session:
            rows = session.scalars(
                select(AdminActionLog).order_by(AdminActionLog.id.desc()).limit(cap)
            ).all()
        return [
            {
                "id": row.id,
                "actor": row.actor,
                "method": row.method,
                "path": row.path,
                "status_code": row.status_code,
                "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
                if row.created_at
                else None,
            }
            for row in rows
        ]


__all__ = ["AdminAuditService"]
