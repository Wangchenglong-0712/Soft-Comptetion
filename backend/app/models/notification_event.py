"""通知通道投递结果事件：记录每个外部/站内通道最近一次真实投递结果。

用于状态接口与用户端「通知通道自检」展示每通道最近成功/失败原因，并识别“主通道失败、
其他通道接管/回退站内”的降级状态；只存摘要，不存通知正文或密钥。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class NotificationChannelEvent(Base):
    __tablename__ = "notification_channel_events"
    __table_args__ = (
        Index("ix_notification_channel_events_user_created", "user_id", "created_at"),
        Index("ix_notification_channel_events_user_channel", "user_id", "channel"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="decision_card", nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<NotificationChannelEvent #{self.id} user={self.user_id} {self.channel} ok={self.ok}>"
