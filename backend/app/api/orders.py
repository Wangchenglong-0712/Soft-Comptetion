"""委托单 REST 路由：解析 / 创建 / 列表 / 生效 / 终止 / 回执 / 日历。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select

from app.api.deps import get_runtime, require_admin_or_scoped
from app.api.serialize import order_out, receipt_out
from app.engines.executor import ExecutionError
from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderStatus, ReceiptAction
from app.models import DelegationOrder, Receipt
from app.runtime import Runtime
from app.services.calendar import build_order_ics
from app.services.order_service import DuplicateActiveOrderError, OrderEditError

router = APIRouter(prefix="/orders", tags=["orders"])


class ParseRequest(BaseModel):
    text: str


class UpdateRequest(BaseModel):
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
async def list_orders(
    user_id: str | None = None,
    rt: Runtime = Depends(get_runtime),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """列表按角色：带 user_id = 用户端只看自己的委托；不带 = 管理员端（需口令）看全部。"""
    require_admin_or_scoped(rt, user_id, x_admin_token)
    with rt.session_factory() as session:
        stmt = select(DelegationOrder).order_by(DelegationOrder.id.desc())
        if user_id:
            stmt = stmt.where(DelegationOrder.user_id == user_id)
        orders = session.scalars(stmt).all()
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


@router.post("/{order_id}/update")
async def update_order(
    order_id: int, body: UpdateRequest, rt: Runtime = Depends(get_runtime)
) -> dict:
    """一句话改委托：“预算改成 700 / 改到后天出发 / 只要直飞”（原地更新，不取消重建）。"""
    with rt.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        ctx = {
            "target": order.target,
            "category": order.category.value,
            "conditions": order.conditions or {},
            "quantity": order.quantity,
            "budget_max": order.budget_max,
        }
    parsed = rt.parser.parse_update(body.text, ctx)
    if not parsed.patch:
        raise HTTPException(status_code=422, detail=parsed.reply or "没听出要改什么，换个说法试试")
    try:
        order, changes = rt.order_service.update_order(
            order_id, parsed.patch, text=body.text, parse_mode=parsed.parse_mode
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OrderEditError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_order_update(order)
    return {"order": order_out(order), "changes": changes, "reply": parsed.reply}


@router.post("/{order_id}/payment/confirm")
def payment_confirm(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    """用户点「我已付款」：待付款 → 已订好（部分锁价则继续蹲剩余）。"""
    try:
        order, done = rt.executor.confirm_payment(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_order_update(order)
    return {"order": order_out(order), "done": done}


@router.post("/{order_id}/payment/abandon")
def payment_abandon(order_id: int, rt: Runtime = Depends(get_runtime)) -> dict:
    """用户点「没付，继续盯」：待付款 → 回蹲守继续盯。"""
    try:
        order = rt.executor.abandon_payment(order_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ExecutionError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    rt.ws_notifier.push_order_update(order)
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
