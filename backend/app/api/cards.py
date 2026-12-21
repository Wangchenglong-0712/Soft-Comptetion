"""决策卡路由：收件箱 + 一键确认/拒绝（执行闭环）。

列表按角色：带 user_id + 用户凭证 = 用户端只看自己的卡；管理员 = 看全部。
确认/拒绝按卡片归属校验：非本人（非管理员）按 404 处理。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import (
    AuthContext,
    ensure_owner_or_admin,
    get_auth,
    get_runtime,
    require_admin_or_scoped,
    trigger_trip_reminder,
)
from app.api.serialize import card_out, order_out
from app.engines.executor import ExecutionError
from app.models import DecisionCard, DelegationOrder
from app.runtime import Runtime

router = APIRouter(prefix="/cards", tags=["cards"])


def _ensure_card_access(rt: Runtime, card_id: int, auth: AuthContext) -> None:
    with rt.session_factory() as session:
        card = session.get(DecisionCard, card_id)
        if card is None:
            raise HTTPException(status_code=404, detail=f"决策卡不存在: #{card_id}")
        order = session.get(DelegationOrder, card.order_id)
        ensure_owner_or_admin(auth, order.user_id if order is not None else None)


@router.get("")
def list_cards(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    require_admin_or_scoped(rt, user_id, auth)
    with rt.session_factory() as session:
        stmt = (
            select(DecisionCard, DelegationOrder.target)
            .join_from(DecisionCard, DelegationOrder)
            .order_by(DecisionCard.id.desc())
        )
        if user_id:
            stmt = stmt.where(DelegationOrder.user_id == user_id)
        results = session.execute(stmt).all()
        rows = [card_out(card, order_target=target) for card, target in results]
    return {"cards": rows}


@router.post("/{card_id}/confirm")
def confirm_card(
    card_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """一键确认 → 官方渠道下单（含部分成交自动更新）。"""
    _ensure_card_access(rt, card_id, auth)
    try:
        card, order, booking = rt.executor.confirm_card(card_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_card_update(card, order)
    trigger_trip_reminder(rt, order)
    return {"card": card_out(card), "order": order_out(order), "booking": booking}


@router.post("/{card_id}/reject")
def reject_card(
    card_id: int, auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """拒绝 → 委托单回蹲守继续等。"""
    _ensure_card_access(rt, card_id, auth)
    try:
        card, order = rt.executor.reject_card(card_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_card_update(card, order)
    return {"card": card_out(card), "order": order_out(order)}
