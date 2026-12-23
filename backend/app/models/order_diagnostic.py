"""真实巡检未命中诊断：每轮每个盯守委托的筛选漏斗摘要。

记录本轮看到多少报价、因何被过滤（直飞/行李/退改/时段等）、进入预算的数量与最终结果，
用于回答用户“为什么还没通知我 / 为什么不买这班”。只存聚合计数，不含原始页面内容。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class OrderPollDiagnostic(Base):
    __tablename__ = "order_poll_diagnostics"
    __table_args__ = (Index("ix_order_poll_diagnostics_order_created", "order_id", "created_at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(Integer, index=True)
    route: Mapped[str] = mapped_column(String(64), default="")
    query_dates: Mapped[str] = mapped_column(String(160), default="")
    total_quotes: Mapped[int] = mapped_column(Integer, default=0)
    eligible: Mapped[int] = mapped_column(Integer, default=0)
    in_budget: Mapped[int] = mapped_column(Integer, default=0)
    outcome: Mapped[str] = mapped_column(String(32), default="no_quotes")
    rejected: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<OrderPollDiagnostic #{self.id} order={self.order_id} "
            f"outcome={self.outcome} quotes={self.total_quotes}>"
        )
