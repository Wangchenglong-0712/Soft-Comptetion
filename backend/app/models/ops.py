"""跨进程运行状态：后台任务互斥锁 + 共享限流事件（SQLite 外部存储支持）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Float, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class RuntimeLock(Base):
    """后台任务分布式/跨进程租约锁（单行按 name 唯一，过期可被抢占）。"""

    __tablename__ = "runtime_locks"

    name: Mapped[str] = mapped_column(String(64), primary_key=True)
    owner: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)


class RateLimitEvent(Base):
    """数据库后端限流事件（滑动窗口；支持多进程共享同一 SQLite 文件）。"""

    __tablename__ = "rate_limit_events"
    __table_args__ = (Index("ix_rate_limit_events_bucket_ts", "bucket_key", "ts"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    bucket_key: Mapped[str] = mapped_column(String(160), nullable=False)
    ts: Mapped[float] = mapped_column(Float, nullable=False)
