"""演示控制台路由：一键注入事件 / 重置演示数据 / 预置演示数据（仅管理员）。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_runtime
from app.runtime import Runtime
from app.services.demo_sandbox import (
    DEFAULT_SEED_USER_ID,
    reset_demo_data,
    seed_orders_for_user,
)

router = APIRouter(prefix="/demo", tags=["demo"])

_SCENARIOS = {
    # 机票故事线（主演示）
    "flight_price_drop": "inject_flight_price_drop",
    "flight_one_left": "inject_flight_one_left",
    "flight_price_up": "inject_flight_price_up",
    "flight_wrong_time": "inject_flight_wrong_time",
    "flight_soon": "inject_flight_soon",
    "scalper_flight": "inject_scalper_flight",
    # 跨品类扩展（保留 API，验证架构通用性）
    "refund_exhibition": "inject_refund_exhibition",
    "hotpot_vacancy": "inject_hotpot_vacancy",
    "scalper_high_price": "inject_scalper_high_price",
}


@router.post("/inject/{scenario}")
def inject_event(
    scenario: str,
    deadline_minutes: int | None = None,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """现场注入事件（演示高光），驱动全链路。"""
    attr = _SCENARIOS.get(scenario)
    if attr is None:
        raise HTTPException(status_code=404, detail=f"未知演示场景: {scenario}")
    if deadline_minutes is not None:
        with rt.card_generator.window_override(deadline_minutes):
            event = getattr(rt.injector, attr)()
    else:
        event = getattr(rt.injector, attr)()
    return {"event": event}


@router.post("/sweep")
def sweep_now(rt: Runtime = Depends(get_runtime)) -> dict:
    """手动触发一轮清扫（演示超时释放不必等 30 秒调度）。"""
    return {"stats": rt.sweeper.sweep_once()}


@router.post("/poll")
def poll_real_flights(rt: Runtime = Depends(get_runtime)) -> dict:
    """手动触发一轮真实盯票巡检（同步路由走线程池，子进程查询不阻塞事件循环）。"""
    if rt.real_flight_poller is None:
        raise HTTPException(
            status_code=409,
            detail="真实盯票未启用：在 backend/.env 中设置 REAL_FLIGHT_ENABLED=true 并重启服务",
        )
    stats = rt.real_flight_poller.poll_once()
    return {"stats": stats, "source_health": rt.source_health.status()}


@contextmanager
def _demo_guard(rt: Runtime) -> Iterator[None]:
    """重置/预置与真实巡检互斥：避免巡检结果写回刚清空的演示现场。"""
    poller = rt.real_flight_poller
    if poller is not None:
        with poller.exclusive():
            yield
    else:
        yield


@router.post("/reset")
def reset_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """只清空演示身份的数据（真实用户委托/审计链/偏好等全部保留）。"""
    with _demo_guard(rt):
        counts = reset_demo_data(rt)
    return {"status": "reset", "deleted": counts}


@router.post("/seed")
def seed_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """重置演示数据 + 预置 3 条 u_seed 示例委托 + 等待洞察历史报价（看板开场画面）。"""
    with _demo_guard(rt):
        reset_demo_data(rt)
        created, history_count = seed_orders_for_user(rt, DEFAULT_SEED_USER_ID)
    return {"status": "seeded", "orders": created, "history_offers": history_count}


@router.post("/seed-multicategory")
def seed_demo_multicategory(rt: Runtime = Depends(get_runtime)) -> dict:
    """重置演示数据 + 预置机票 3 条 + 展览退票/餐厅空位 2 条 Mock 委托（统一委托引擎演示）。"""
    with _demo_guard(rt):
        reset_demo_data(rt)
        created, history_count = seed_orders_for_user(
            rt, DEFAULT_SEED_USER_ID, include_mock_categories=True
        )
    return {
        "status": "seeded",
        "orders": created,
        "history_offers": history_count,
        "categories": ["flight", "flight", "flight", "ticket", "restaurant"],
    }
