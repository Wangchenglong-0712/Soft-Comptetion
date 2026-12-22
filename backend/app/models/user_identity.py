"""多设备身份迁移：一次性迁移码 + 多设备令牌（支持同一匿名身份在多设备同时使用）。

- 迁移码：6 位、默认 10 分钟过期、一次性使用，由已登录设备生成、新设备凭码换取新设备令牌；
- 设备令牌：每个设备一个独立随机 secret，只存 SHA-256 摘要；旧设备令牌继续有效，可单独吊销；
- 兼容旧匿名身份：users.secret_hash 仍作为首个设备凭证参与校验。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class UserDeviceToken(Base):
    __tablename__ = "user_device_tokens"
    __table_args__ = (Index("ix_user_device_tokens_user_id", "user_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    label: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UserTransferCode(Base):
    __tablename__ = "user_transfer_codes"

    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), nullable=False, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    used: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)
