"""AI 主理值守数据模型：值守回合日志、策略建议与可逆小代办。

- ``AIWatchLog``：每轮 AI 值守（静默/提醒/策略建议/决策卡解读/澄清）的结构化判断与依据，
  用于用户端「AI 值守日志」时间线与管理端「AI 值守室」指标；
- ``AIStrategyProposal``：AI 生成的盯守策略调整建议（放宽预算/日期/时段等），
  必须经用户确认后才会改单，拒绝/采纳都留状态；
- ``AIAutoAction``：授予「助手代办」档位后 AI 自主完成的可逆小事（加清单项/写搭子消息草稿/
  整理备选摘要等），每件都留回执并支持一键撤销。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class AIWatchLog(Base):
    __tablename__ = "ai_watch_logs"
    __table_args__ = (
        Index("ix_ai_watch_logs_user_created", "user_id", "created_at"),
        Index("ix_ai_watch_logs_order_created", "order_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    trigger: Mapped[str] = mapped_column(String(32), default="poll")
    action: Mapped[str] = mapped_column(String(32), default="silent", index=True)
    summary: Mapped[str] = mapped_column(String(400), default="")
    reason: Mapped[str] = mapped_column(String(400), default="")
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    invocation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


class AIStrategyProposal(Base):
    __tablename__ = "ai_strategy_proposals"
    __table_args__ = (
        Index("ix_ai_strategy_proposals_order_status", "order_id", "status"),
        Index("ix_ai_strategy_proposals_user_created", "user_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("delegation_orders.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(16), default="adjustment")
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    title: Mapped[str] = mapped_column(String(160), default="")
    summary: Mapped[str] = mapped_column(String(500), default="")
    patch: Mapped[dict] = mapped_column(JSON, default=dict)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    option_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source: Mapped[str] = mapped_column(String(32), default="rules")
    mode: Mapped[str] = mapped_column(String(16), default="local")
    invocation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AIAutoAction(Base):
    __tablename__ = "ai_auto_actions"
    __table_args__ = (
        Index("ix_ai_auto_actions_user_created", "user_id", "created_at"),
        Index("ix_ai_auto_actions_order_created", "order_id", "created_at"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    action_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200), default="")
    summary: Mapped[str] = mapped_column(String(500), default="")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    undo_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="done", index=True)
    invocation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


__all__ = ["AIWatchLog", "AIStrategyProposal", "AIAutoAction"]
