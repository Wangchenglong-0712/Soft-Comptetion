"""回执服务：全链路动作留痕，只增不改（审计核心）。"""

from __future__ import annotations

from sqlalchemy.orm import Session

from app.enums import ReceiptAction
from app.models import Receipt


def record_receipt(
    session: Session,
    order_id: int | None,
    action: ReceiptAction,
    detail: dict | None = None,
) -> Receipt:
    receipt = Receipt(order_id=order_id, action=action, detail=detail or {})
    session.add(receipt)
    return receipt
