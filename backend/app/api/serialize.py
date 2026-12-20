"""API 序列化：本地时间与倒计时在后端算好，前端零时区处理。"""

from __future__ import annotations

from app.models import DecisionCard, DelegationOrder, Receipt
from app.services.clock import now_utc, utc_to_local


def _fmt(dt) -> str | None:
    return dt.strftime("%m-%d %H:%M") if dt else None


def order_out(order: DelegationOrder) -> dict:
    return {
        "id": order.id,
        "user_id": order.user_id,
        "target": order.target,
        "category": order.category.value,
        "conditions": order.conditions or {},
        "quantity": order.quantity,
        "budget_max": order.budget_max,
        "alternatives": order.alternatives or [],
        "status": order.status.value,
        "valid_until_utc": order.valid_until.isoformat(),
        "valid_until_local": _fmt(utc_to_local(order.valid_until)),
        "created_at_local": _fmt(utc_to_local(order.created_at)),
    }


def card_out(card: DecisionCard, order_target: str | None = None) -> dict:
    remaining = max(0, int((card.deadline_at - now_utc()).total_seconds()))
    return {
        "id": card.id,
        "order_id": card.order_id,
        "order_target": order_target,
        "title": card.title,
        "price": card.price,
        "quantity": card.quantity,
        "alternatives": card.alternatives or [],
        "reasons": card.reasons or [],
        "weather": card.weather,
        "status": card.status.value,
        "remaining_seconds": remaining,
        "deadline_local": _fmt(utc_to_local(card.deadline_at)),
        "created_at_local": _fmt(utc_to_local(card.created_at)),
    }


def receipt_out(receipt: Receipt) -> dict:
    return {
        "id": receipt.id,
        "order_id": receipt.order_id,
        "action": receipt.action.value,
        "detail": receipt.detail or {},
        "created_at_local": _fmt(utc_to_local(receipt.created_at)),
    }
