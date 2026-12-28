"""真实盯票调度状态：把每单最近巡检时间持久化，重启/多实例共享同一调度节奏。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class OrderSchedulerState(Base):
    __tablename__ = "order_scheduler_states"

    order_id: Mapped[int] = mapped_column(
        ForeignKey("delegation_orders.id", ondelete="CASCADE"), primary_key=True
    )
    last_polled_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, default=now_utc
    )

    def __repr__(self) -> str:  # pragma: no cover
        return f"<OrderSchedulerState order={self.order_id} last={self.last_polled_at}>"
