"""演示控制台路由：一键注入事件 / 重置演示现场 / 预置演示数据。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import get_runtime
from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderCategory
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightPollLog,
    FlightPriceSnapshot,
    FlightReminder,
    MonitorEvent,
    Receipt,
    ReceiptAuditChain,
    ReceiptAuditState,
    SourceHealth,
    TripReminderDispatch,
)
from app.runtime import Runtime
from app.services.clock import now_utc, shanghai_now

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
    """现场注入事件（演示高光），驱动全链路。

    deadline_minutes：临时缩短确认窗口（演示"超时自动释放"用），
    仅对本次注入生效（线程隔离的 override，不修改全局默认窗口）。
    同步路由走线程池：事件处理里的同步 DB / 高德天气调用不阻塞事件循环。
    """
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


def _reset_demo_locked(rt: Runtime) -> None:
    """调用方需已持有 _demo_guard。"""
    rt.mock_ticket.reset()
    rt.mock_restaurant.reset()
    rt.mock_flight.reset()
    with rt.session_factory.begin() as session:
        for model in (
            DecisionCard,
            ReceiptAuditChain,
            ReceiptAuditState,
            SourceHealth,
            Receipt,
            MonitorEvent,
            FlightReminder,
            TripReminderDispatch,
            DelegationOrder,
            FlightPriceSnapshot,
            FlightPollLog,
        ):
            session.query(model).delete()
    # SQLite 清空表后会复用自增 id：同步清掉清扫器的内存提醒去重状态
    rt.sweeper.reset_state()
    # 清空免打扰暂存事件：旧现场的事件不应在之后误触发新委托单
    rt.monitor_engine.reset_deferred()
    # 数据源健康度：清空半开试探内存标记（表已在上面清空）
    rt.source_health.reset()


@router.post("/reset")
def reset_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """清空演示数据 + Mock 库存（含价格快照/巡检日志），彩排可反复进行。"""
    with _demo_guard(rt):
        _reset_demo_locked(rt)
    return {"status": "reset"}


def _seed_specs() -> list[tuple[str, dict]]:
    """预置 3 条机票蹲守单（u_seed 用户，不与现场 u_demo 演示冲突）。

    覆盖：指定航班+晚班偏好 / 后天出行 / 下周灵活日期+只直飞经济舱。
    """
    today = shanghai_now().date()
    soon_date = (today + timedelta(days=2)).isoformat()
    days_until_monday = (7 - today.weekday()) % 7 or 7
    next_monday = today + timedelta(days=days_until_monday)
    next_sunday = next_monday + timedelta(days=6)
    valid_until = now_utc() + timedelta(days=7)
    common = {"valid_until": valid_until, "category": OrderCategory.FLIGHT}
    return [
        (
            "u_seed",
            {
                **common,
                "target": "MU5108 福州-成都",
                "conditions": {
                    "flight_no": "MU5108",
                    "route": "福州-成都",
                    "date": "2027-02-14",
                    "time_pref": "晚",
                },
                "quantity": 2,
                "budget_max": 800,
                "raw_text": "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张",
            },
        ),
        (
            "u_seed",
            {
                **common,
                "target": "MU5209 福州-成都",
                "conditions": {"flight_no": "MU5209", "route": "福州-成都", "date": soon_date},
                "quantity": 1,
                "budget_max": 800,
                "raw_text": "帮我蹲后天MU5209福州到成都的特价机票，预算800，一张",
            },
        ),
        (
            "u_seed",
            {
                **common,
                "target": "福州-成都",
                "conditions": {
                    "route": "福州-成都",
                    "date_start": next_monday.isoformat(),
                    "date_end": next_sunday.isoformat(),
                    "direct_only": "true",
                    "cabin": "economy",
                },
                "quantity": 1,
                "budget_max": 800,
                "raw_text": "帮我盯下周福州到成都的机票，哪天便宜哪天走，直飞，经济舱，预算800，一张",
            },
        ),
    ]


@router.post("/seed")
def seed_demo(rt: Runtime = Depends(get_runtime)) -> dict:
    """重置 + 预置 3 条蹲守中的示例委托单（看板开场画面）。"""
    created = []
    with _demo_guard(rt):
        _reset_demo_locked(rt)
        for user_id, fields in _seed_specs():
            spec = ParsedOrderSpec(**fields, parse_mode="rules")
            order = rt.order_service.create_from_spec(spec, user_id=user_id)
            rt.order_service.activate(order.id)
            created.append(order.id)
    return {"status": "seeded", "orders": created}
