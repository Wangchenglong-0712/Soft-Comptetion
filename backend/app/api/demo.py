"""演示控制台路由：一键注入事件 / 重置演示现场 / 预置演示数据。"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import get_runtime
from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderCategory
from app.models import DecisionCard, DelegationOrder, MonitorEvent, Receipt
from app.runtime import Runtime
from app.services.clock import next_weekday, now_utc, shanghai_now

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


def _seed_specs() -> list[tuple[str, dict]]:
    """预置 4 条演示委托单（u_seed 用户，不与现场 u_demo 演示冲突）。"""
    saturday = next_weekday(5).isoformat()
    soon_date = (shanghai_now().date() + timedelta(days=2)).isoformat()
    valid_until = now_utc() + timedelta(days=7)
    common = {"valid_until": valid_until}
    return [
        (
            "u_seed",
            {
                **common,
                "target": "梵高光影艺术展",
                "category": OrderCategory.TICKET,
                "conditions": {"date": saturday},
                "quantity": 2,
                "budget_max": 200,
                "raw_text": "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我",
            },
        ),
        (
            "u_seed",
            {
                **common,
                "target": "海底捞·软件园店",
                "category": OrderCategory.RESTAURANT,
                "conditions": {"date": saturday},
                "quantity": 4,
                "raw_text": "帮我蹲周六晚上海底捞·软件园店的空位，四个人",
            },
        ),
        (
            "u_seed",
            {
                **common,
                "target": "MU5108",
                "category": OrderCategory.FLIGHT,
                "conditions": {"flight_no": "MU5108", "date": "2027-02-14"},
                "quantity": 2,
                "budget_max": 800,
                "raw_text": "帮我蹲2月14日MU5108的机票，预算800，两张",
            },
        ),
        (
            "u_seed",
            {
                **common,
                "target": "MU5209",
                "category": OrderCategory.FLIGHT,
                "conditions": {"flight_no": "MU5209", "date": soon_date},
                "quantity": 1,
                "budget_max": 800,
                "raw_text": "帮我蹲后天MU5209的特价机票，预算800，一张，出现先问我",
            },
        ),
    ]


@router.post("/seed")
async def seed_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """重置 + 预置 4 条蹲守中的示例委托单（看板开场画面）。"""
    await reset_demo(rt)
    created = []
    for user_id, fields in _seed_specs():
        spec = ParsedOrderSpec(**fields, parse_mode="rules")
        order = rt.order_service.create_from_spec(spec, user_id=user_id)
        rt.order_service.activate(order.id)
        created.append(order.id)
    return {"status": "seeded", "orders": created}
