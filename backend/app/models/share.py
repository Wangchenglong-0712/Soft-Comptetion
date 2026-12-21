"""家庭/搭子共享委托：邀请码、成员偏好、共识与对决策卡的投票。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class OrderShare(Base):
    __tablename__ = "order_shares"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("delegation_orders.id"), unique=True, index=True
    )
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    created_by: Mapped[str] = mapped_column(String(64))
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)


class OrderMember(Base):
    __tablename__ = "order_members"
    __table_args__ = (
        UniqueConstraint("order_id", "user_id", name="uq_order_member_user"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("delegation_orders.id"), index=True
    )
    user_id: Mapped[str] = mapped_column(String(64), index=True)
    display_name: Mapped[str] = mapped_column(String(32), default="成员")
    role: Mapped[str] = mapped_column(String(16), default="member")  # owner / member
    budget_max: Mapped[int | None] = mapped_column(Integer, nullable=True)
    time_pref: Mapped[str | None] = mapped_column(String(8), nullable=True)
    direct_only: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    cabin: Mapped[str | None] = mapped_column(String(16), nullable=True)
    airline: Mapped[str | None] = mapped_column(String(32), nullable=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="joined")  # joined / left
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)


class OrderMemberVote(Base):
    __tablename__ = "order_member_votes"
    __table_args__ = (
        UniqueConstraint("member_id", "card_id", name="uq_vote_member_card"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    member_id: Mapped[int] = mapped_column(ForeignKey("order_members.id"), index=True)
    card_id: Mapped[int] = mapped_column(ForeignKey("decision_cards.id"), index=True)
    vote: Mapped[str] = mapped_column(String(16))  # agree / wait
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, onupdate=now_utc)
