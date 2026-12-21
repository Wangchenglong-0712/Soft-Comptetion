"""定时出行提醒发送记录：(order_id, stage, trip_date) 唯一，保证重启/重置后不重复打扰。

stage: booked（订票成功）/ eve（出发前一天）/ day（出发当天）
trip_date: 行程日期 ISO；booked 阶段为空串（每个委托单只发一次）
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class TripReminderDispatch(Base):
    __tablename__ = "trip_reminder_dispatches"
    __table_args__ = (
        UniqueConstraint("order_id", "stage", "trip_date", name="uq_trip_reminder_dispatch"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("delegation_orders.id"), index=True)
    stage: Mapped[str] = mapped_column(String(16))
    trip_date: Mapped[str] = mapped_column(String(16), default="")
    sent_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<TripReminderDispatch order={self.order_id} {self.stage} {self.trip_date}>"
