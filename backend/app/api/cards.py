"""决策卡路由：手机收件箱 + 一键确认/拒绝（执行闭环）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import get_runtime
from app.api.serialize import card_out, order_out
from app.engines.executor import ExecutionError
from app.models import DelegationOrder, DecisionCard
from app.runtime import Runtime

router = APIRouter(prefix="/cards", tags=["cards"])


@router.get("")
async def list_cards(rt: Runtime = Depends(get_runtime)) -> dict:
    rows = []
    with rt.session_factory() as session:
        results = session.execute(
            select(DecisionCard, DelegationOrder.target)
            .join_from(DecisionCard, DelegationOrder)
            .order_by(DecisionCard.id.desc())
        ).all()
        rows = [card_out(card, order_target=target) for card, target in results]
    return {"cards": rows}


@router.post("/{card_id}/confirm")
async def confirm_card(card_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    """一键确认 → 官方渠道下单（含部分成交自动更新）。"""
    try:
        card, order, booking = rt.executor.confirm_card(card_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_card_update(card, order)
    return {"card": card_out(card), "order": order_out(order), "booking": booking}


@router.post("/{card_id}/reject")
async def reject_card(card_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    """拒绝 → 委托单回蹲守继续等。"""
    try:
        card, order = rt.executor.reject_card(card_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_card_update(card, order)
    return {"card": card_out(card), "order": order_out(order)}
