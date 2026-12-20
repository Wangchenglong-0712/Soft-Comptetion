"""演示控制台路由：一键注入事件 / 重置演示现场。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import get_runtime
from app.models import DecisionCard, DelegationOrder, MonitorEvent, Receipt
from app.runtime import Runtime

router = APIRouter(prefix="/demo", tags=["demo"])

_SCENARIOS = {
    "refund_exhibition": "inject_refund_exhibition",
    "hotpot_vacancy": "inject_hotpot_vacancy",
    "flight_one_left": "inject_flight_one_left",
    "scalper_high_price": "inject_scalper_high_price",
}


@router.post("/inject/{scenario}")
async def inject_event(scenario: str, rt: Runtime = Depends(get_runtime)) -> dict:
    """现场注入事件（演示高光），驱动全链路。"""
    attr = _SCENARIOS.get(scenario)
    if attr is None:
        raise HTTPException(status_code=404, detail=f"未知演示场景: {scenario}")
    event = getattr(rt.injector, attr)()
    return {"event": event}


@router.post("/reset")
async def reset_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """清空演示数据 + Mock 库存，彩排可反复进行。"""
    rt.mock_ticket.reset()
    rt.mock_restaurant.reset()
    rt.mock_flight.reset()
    with rt.session_factory.begin() as session:
        for model in (DecisionCard, Receipt, MonitorEvent, DelegationOrder):
            session.query(model).delete()
    return {"status": "reset"}
