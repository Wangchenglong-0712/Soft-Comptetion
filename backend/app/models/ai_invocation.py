"""AI 调用审计：记录每次 AI 参与（云端大模型/本地模型/规则降级）的可解释证据。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class AIInvocation(Base):
    __tablename__ = "ai_invocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    purpose: Mapped[str] = mapped_column(String(64), index=True)
    provider: Mapped[str] = mapped_column(String(32), default="local")
    model: Mapped[str] = mapped_column(String(96), default="")
    mode: Mapped[str] = mapped_column(String(16), default="local")  # cloud / local / fallback / rules
    status: Mapped[str] = mapped_column(String(16), default="ok")  # ok / fallback / error
    latency_ms: Mapped[int] = mapped_column(Integer, default=0)
    # 云端大模型 token 用量（服务端返回的 usage；本地/规则调用恒为 0，不估算编造）
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    input_summary: Mapped[str] = mapped_column(String(320), default="")
    output_summary: Mapped[str] = mapped_column(String(320), default="")
    checks_passed: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    adopted: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, index=True)
