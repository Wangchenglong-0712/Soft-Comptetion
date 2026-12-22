"""外部通知投递 outbox：Webhook / 飞书应用消息失败后持久化重试，避免通知静默丢失。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class NotificationDelivery(Base):
    __tablename__ = "notification_deliveries"
    __table_args__ = (
        Index("ix_notification_deliveries_status_next", "status", "next_attempt_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    # 归属用户（用于用户数据删除/演示数据隔离时一并清理；管理员告警等系统通知为空）
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    channel: Mapped[str] = mapped_column(String(32), default="webhook", nullable=False)
    kind: Mapped[str] = mapped_column(String(32), default="decision_card", nullable=False)
    # webhook URL 或飞书 open_id；对外展示时由 API 层脱敏
    target: Mapped[str] = mapped_column(String(1024), nullable=False)
    # 已格式化好的最终发送体（Webhook 为飞书/企微/钉钉协议 JSON；飞书应用为 {"text": "..."}）
    payload: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    # pending（等待重试）/ sent（成功）/ dead（超过最大重试次数）
    status: Mapped[str] = mapped_column(String(16), default="pending", nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(500), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime, default=now_utc, onupdate=now_utc, nullable=False
    )

    def __repr__(self) -> str:  # pragma: no cover
        return (
            f"<NotificationDelivery #{self.id} {self.channel} {self.kind} "
            f"{self.status} attempts={self.attempts}>"
        )
