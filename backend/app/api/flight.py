"""真实巡检记录路由：看板“巡检记录”用（查了哪条航线、几班直达、最低价、命中几单）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from app.api.deps import get_runtime
from app.models import FlightPollLog
from app.runtime import Runtime
from app.services.clock import utc_to_local

router = APIRouter(prefix="/flight", tags=["flight"])


@router.get("/health")
def source_health(rt: Runtime = Depends(get_runtime)) -> dict:
    """数据源健康度面板：状态机、最近成功/失败、连续失败、耗时、退避与窗口失败率。"""
    return {
        "enabled": rt.settings.source_health_enabled,
        "real_flight_enabled": rt.settings.real_flight_enabled,
        "default_source": rt.source_health.source,
        "sources": rt.source_health.list_statuses(),
        "source_chain": getattr(rt.real_flight_poller, "_source", None).stats()
        if rt.real_flight_poller is not None
        and hasattr(getattr(rt.real_flight_poller, "_source", None), "stats")
        else None,
    }


@router.post("/poll")
def poll_real_flights(rt: Runtime = Depends(get_runtime)) -> dict:
    """管理员手动触发一轮真实盯票巡检（同步路由走线程池，子进程查询不阻塞事件循环）。"""
    if rt.real_flight_poller is None:
        raise HTTPException(
            status_code=409,
            detail="真实盯票未启用：在 backend/.env 中设置 REAL_FLIGHT_ENABLED=true 并重启服务",
        )
    stats = rt.real_flight_poller.poll_once()
    return {"stats": stats, "source_health": rt.source_health.status()}


@router.get("/polls")
def list_polls(limit: int = 20, rt: Runtime = Depends(get_runtime)) -> dict:
    limit = max(1, min(limit, 100))
    with rt.session_factory() as session:
        rows = session.scalars(
            select(FlightPollLog).order_by(FlightPollLog.id.desc()).limit(limit)
        ).all()
        return {
            "polls": [
                {
                    "id": r.id,
                    "route": r.route,
                    "date": r.query_date,
                    "directs": r.directs,
                    "min_price": r.min_price,
                    "hits": r.hits,
                    "failed": r.failed,
                    "checked_at_local": utc_to_local(r.created_at).strftime("%m-%d %H:%M"),
                }
                for r in rows
            ]
        }
