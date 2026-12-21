"""出行提醒清单项：提醒助手为已成交机票委托单生成的必备物品 / 乘机提醒。

- 系统项（rule/weather）由规则 + 目的地天气生成，可勾选「已准备」，不可删除；
- 自定义项（user）由用户添加，可勾选、可删除；
- (order_id, item_key) 唯一：幂等生成，重复打开清单不重复插入。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class FlightReminder(Base):
    __tablename__ = "flight_reminders"
    __table_args__ = (
        UniqueConstraint("order_id", "item_key", name="uq_flight_reminders_order_key"),
        Index("ix_flight_reminders_order_sort", "order_id", "sort_order"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("delegation_orders.id"), index=True)
    item_key: Mapped[str] = mapped_column(
        String(64), comment="幂等键：规则/天气项固定 key，自定义项 user-xxxx"
    )
    title: Mapped[str] = mapped_column(String(128))
    note: Mapped[str] = mapped_column(String(256), default="", comment="说明 / 乘机注意事项")
    category: Mapped[str] = mapped_column(
        String(32), default="other", comment="document/electronics/luggage/health/weather/other"
    )
    source: Mapped[str] = mapped_column(
        String(16), default="rule", comment="rule（规则）/ weather（天气）/ user（自定义）"
    )
    sort_order: Mapped[int] = mapped_column(Integer, default=100)
    done: Mapped[bool] = mapped_column(Boolean, default=False, comment="用户是否已勾选「已准备」")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<FlightReminder #{self.id} order={self.order_id} {self.item_key} done={self.done}>"
