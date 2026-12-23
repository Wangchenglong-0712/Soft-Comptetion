"""AI 主动守候日报：按用户/本地日期持久化一份有事实依据的每日简报。

- 同一用户同一本地日期只保留一份（unique user_id + brief_date），重复触发自动跳过；
- payload 保存结构化简报（含每条委托的状态/变化/建议与来源标注），可回看与导出；
- 属于用户数据：导出与删除均覆盖本表。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class DailyBrief(Base):
    __tablename__ = "daily_briefs"
    __table_args__ = (
        UniqueConstraint("user_id", "brief_date", name="uq_daily_briefs_user_date"),
        Index("ix_daily_briefs_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    brief_date: Mapped[str] = mapped_column(String(16), comment="本地日期 YYYY-MM-DD")
    source: Mapped[str] = mapped_column(String(32), default="local_model")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<DailyBrief #{self.id} user={self.user_id} date={self.brief_date}>"
