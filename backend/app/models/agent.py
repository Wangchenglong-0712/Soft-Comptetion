"""AI 智能体会话与运行记录：多轮记忆、工具轨迹与待确认方案（human-in-the-loop）。

- ``AgentSession``：用户与智能体的会话，保存最近上下文（含待确认方案）；
- ``AgentRun``：每一轮运行的完整可观测记录（工作流/模式/工具步骤/护栏/耗时）；
- 只存必要摘要与结构化结果，不保存密钥；用户数据删除时一并清理。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class AgentSession(Base):
    __tablename__ = "agent_sessions"

    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    title: Mapped[str] = mapped_column(String(120), default="")
    workflow: Mapped[str] = mapped_column(String(32), default="concierge")
    channel: Mapped[str] = mapped_column(String(16), default="api")
    status: Mapped[str] = mapped_column(String(16), default="active")
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class AgentRun(Base):
    __tablename__ = "agent_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    channel: Mapped[str] = mapped_column(String(16), default="api")
    workflow: Mapped[str] = mapped_column(String(32), default="concierge")
    input_text: Mapped[str] = mapped_column(Text, default="")
    reply: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="completed")
    mode: Mapped[str] = mapped_column(String(16), default="local")
    provider: Mapped[str] = mapped_column(String(32), default="local")
    model: Mapped[str] = mapped_column(String(96), default="")
    plan: Mapped[list] = mapped_column(JSON, default=list)
    steps: Mapped[list] = mapped_column(JSON, default=list)
    sources: Mapped[list] = mapped_column(JSON, default=list)
    proposals: Mapped[list] = mapped_column(JSON, default=list)
    guardrails: Mapped[dict] = mapped_column(JSON, default=dict)
    fallback_reason: Mapped[str | None] = mapped_column(String(320), nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    invocation_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)


__all__ = ["AgentSession", "AgentRun"]
