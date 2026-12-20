"""委托单 REST 路由：解析 / 创建 / 列表 / 生效 / 终止 / 回执 / 日历。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import get_runtime
from app.api.serialize import order_out, receipt_out
from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderStatus, ReceiptAction
from app.models import DelegationOrder, Receipt
from app.runtime import Runtime
from app.services.calendar import build_order_ics
from app.services.order_service import DuplicateActiveOrderError

router = APIRouter(prefix="/orders", tags=["orders"])


class ParseRequest(BaseModel):
    text: str


class CreateOrderRequest(ParsedOrderSpec):
    user_id: str = "u_demo"


@router.post("/parse")
async def parse_order(body: ParseRequest, rt: Runtime = Depends(get_runtime)) -> dict:
    """一句话 → 结构化委托单（含缺信息追问），预览用，不落库。"""
    spec = rt.parser.parse(body.text)
    return {"spec": spec.model_dump(mode="json")}


@router.post("")
async def create_order(body: CreateOrderRequest, rt: Runtime = Depends(get_runtime)) -> dict:
    """委托单落库（草稿状态）。"""
    try:
        order = rt.order_service.create_from_spec(body, user_id=body.user_id)
    except DuplicateActiveOrderError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"order": order_out(order)}


@router.get("")
async def list_orders(rt: Runtime = Depends(get_runtime)) -> dict:
    with rt.session_factory() as session:
        orders = session.scalars(
            select(DelegationOrder).order_by(DelegationOrder.id.desc())
        ).all()
        return {"orders": [order_out(order) for order in orders]}


@router.get("/{order_id}")
async def get_order(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    with rt.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        return {"order": order_out(order)}


@router.post("/{order_id}/activate")
async def activate_order(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    try:
        order = rt.order_service.activate(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"order": order_out(order)}


@router.post("/{order_id}/cancel")
async def cancel_order(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    try:
        order = rt.order_service.cancel(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:  # 状态机非法迁移（如已成交）
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"order": order_out(order)}


@router.get("/{order_id}/receipts")
async def order_receipts(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    with rt.session_factory() as session:
        if session.get(DelegationOrder, order_id) is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        receipts = session.scalars(
            select(Receipt)
            .where(Receipt.order_id == order_id)
            .order_by(Receipt.id.asc())
        ).all()
        return {"receipts": [receipt_out(r) for r in receipts]}


@router.get("/{order_id}/calendar.ics")
async def order_calendar(order_id: int, rt: Runtime = Depends(get_runtime)) -> Response:
    """已成交委托单一键导出日历（.ics）。"""
    with rt.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        if order.status is not OrderStatus.EXECUTED:
            raise HTTPException(status_code=409, detail="仅已成交委托单提供日历导出")
        executed = session.scalars(
            select(Receipt).where(
                Receipt.order_id == order_id,
                Receipt.action == ReceiptAction.EXECUTED,
            )
        ).all()
        ics_text = build_order_ics(order, executed)

    return Response(
        content=ics_text,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="wait4you-order-{order_id}.ics"'
        },
    )
