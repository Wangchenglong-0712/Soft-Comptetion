"""回执审计链：每条回执的哈希链锚点（只增不改，独立表避免 ALTER 旧库）。

hash = sha256(prev_hash + "|" + canonical_json({order_id, action, detail, created_at}))
首条回执的 prev_hash 为 "GENESIS"；链按委托单分别维护（order_id 为空时归入全局清理审计链）。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class ReceiptAuditChain(Base):
    __tablename__ = "receipt_audit_chain"
    __table_args__ = (
        UniqueConstraint("receipt_id", name="uq_receipt_audit_chain_receipt"),
        Index("ix_receipt_audit_chain_order_id", "order_id"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    receipt_id: Mapped[int] = mapped_column(ForeignKey("receipts.id"), nullable=False)
    # 冗余存 order_id 便于按委托单查询与校验；order_id 为空表示系统级审计（如用户数据删除）
    order_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    prev_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # 可选 HMAC-SHA256 签名（配置 AUDIT_CHAIN_HMAC_KEY 时写入；旧数据可空，校验时补签）
    signature: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ReceiptAuditChain receipt={self.receipt_id} hash={self.hash[:8]}…>"


class ReceiptAuditState(Base):
    """审计链头状态：记录每条链已入链的回执数与链头哈希，用于发现整段删除。

    chain_key：委托单链为 ``order:<id>``，系统级（order_id 为空）为 ``global``。
    """

    __tablename__ = "receipt_audit_state"

    chain_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    receipt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    head_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc, nullable=False)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<ReceiptAuditState {self.chain_key} count={self.receipt_count}>"
