"""回执服务：全链路动作留痕，只增不改（审计核心）。

每条回执与它的审计链锚点在同一数据库事务中写入；链式哈希逻辑见 audit_chain.py。
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.enums import ReceiptAction
from app.models import Receipt
from app.services.audit_chain import append_chain_for_receipt, backfill_legacy_chain
from app.services.clock import now_utc


def record_receipt(
    session: Session,
    order_id: int | None,
    action: ReceiptAction,
    detail: dict | None = None,
) -> Receipt:
    # 旧库兼容：若该委托单已有旧回执但完全没有审计链，先一次性补链再追加新回执
    if order_id is not None:
        backfill_legacy_chain(session, order_id)
    receipt = Receipt(
        order_id=order_id,
        action=action,
        detail=detail or {},
        created_at=now_utc(),
    )
    session.add(receipt)
    session.flush()  # 取得 receipt.id；与链锚点同一事务
    append_chain_for_receipt(session, receipt)
    return receipt
