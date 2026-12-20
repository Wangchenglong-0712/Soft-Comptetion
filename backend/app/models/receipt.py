"""回执：全链路动作日志，审计核心。只增不改。"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import JSON, DateTime, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.enums import ReceiptAction

from .base import Base, now_utc, str_enum

if TYPE_CHECKING:
    from .delegation_order import DelegationOrder


class Receipt(Base):
    __tablename__ = "receipts"

    id: Mapped[int] = mapped_column(primary_key=True)
    # 无委托单上下文的动作（系统级通知等）可为空；审计日志不随委托单删除
    order_id: Mapped[int | None] = mapped_column(
        ForeignKey("delegation_orders.id"), index=True
    )
    action: Mapped[ReceiptAction] = mapped_column(str_enum(ReceiptAction))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    order: Mapped["DelegationOrder | None"] = relationship(back_populates="receipts")

    def __repr__(self) -> str:  # pragma: no cover
        return f"<Receipt #{self.id} {self.action.value} order={self.order_id}>"
