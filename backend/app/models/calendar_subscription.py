"""系统日历订阅（webcal / ICS feed）：只读令牌，仅返回该用户的盯守/行程事件。

- 只保存 token 的 SHA-256 摘要，原文只在生成时返回一次；
- 重新生成会立即让旧链接失效；用户删除数据/演示清理时同步清理；
- 链接只读、不包含账号口令，也不能用来修改委托。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class CalendarSubscription(Base):
    __tablename__ = "calendar_subscriptions"
    __table_args__ = (
        Index("ix_calendar_subscriptions_user_id", "user_id", unique=True),
        Index("ix_calendar_subscriptions_token_hash", "token_hash", unique=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(64), default="我的望航行程")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<CalendarSubscription #{self.id} user={self.user_id}>"
