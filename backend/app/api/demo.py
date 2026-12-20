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
    "flight_soon": "inject_flight_soon",
    "scalper_high_price": "inject_scalper_high_price",
}


@router.post("/inject/{scenario}")
async def inject_event(
    scenario: str,
    deadline_minutes: int | None = None,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """现场注入事件（演示高光），驱动全链路。

    deadline_minutes：临时缩短确认窗口（演示"超时自动释放"用），
    注入完成即恢复默认 15 分钟。
    """
    attr = _SCENARIOS.get(scenario)
    if attr is None:
        raise HTTPException(status_code=404, detail=f"未知演示场景: {scenario}")
    if deadline_minutes is not None:
        rt.card_generator.window = deadline_minutes
    try:
        event = getattr(rt.injector, attr)()
    finally:
        rt.card_generator.window = 15  # 恢复默认确认窗口
    return {"event": event}


@router.post("/sweep")
async def sweep_now(rt: Runtime = Depends(get_runtime)) -> dict:
    """手动触发一轮清扫（演示超时释放不必等 30 秒调度）。"""
    return {"stats": rt.sweeper.sweep_once()}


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
