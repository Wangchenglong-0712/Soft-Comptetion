"""数据源健康度与熔断状态（W3 创新点 15，按 source 持久化）。

字段与项目计划书 2.3.10 对齐：source, last_success_at, consecutive_failures,
last_error, avg_latency_ms, state, updated_at；另存滑动窗口调用结果与退避状态，
使熔断/半开在进程重启后仍可恢复。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Float, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class SourceHealth(Base):
    __tablename__ = "source_health"

    source: Mapped[str] = mapped_column(String(64), primary_key=True)
    # closed（正常）/ open（熔断暂停）/ half_open（到期试探 1 次）
    state: Mapped[str] = mapped_column(String(16), default="closed", nullable=False)
    last_success_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_failure_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    avg_latency_ms: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    # 最近若干次调用：[{"ok": bool, "at": ISO, "latency_ms": float}]
    recent_calls: Mapped[list] = mapped_column(JSON, default=list)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    next_probe_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    backoff_factor: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<SourceHealth {self.source} {self.state} fails={self.consecutive_failures}>"
