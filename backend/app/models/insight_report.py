"""等待体检 / What-if 报告缓存（W3 创新点 12）。

- 用户主动查看（manual）、等待 24h 无命中（no_hit_24h）、起飞前仍未蹲到（pre_departure）
  生成的报告都会落库，便于回看与自动触发去重（同订单同触发类型只主动推送一次）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class InsightReport(Base):
    __tablename__ = "insight_reports"
    __table_args__ = (
        Index("ix_insight_reports_order_trigger", "order_id", "trigger"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("delegation_orders.id"), index=True)
    trigger: Mapped[str] = mapped_column(String(32), default="manual")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<InsightReport #{self.id} order={self.order_id} trigger={self.trigger}>"
