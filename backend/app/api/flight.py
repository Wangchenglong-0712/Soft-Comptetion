"""真实巡检记录路由：看板“巡检记录”用（查了哪条航线、几班直达、最低价、命中几单）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import get_runtime
from app.models import FlightPollLog
from app.runtime import Runtime
from app.services.clock import utc_to_local

router = APIRouter(prefix="/flight", tags=["flight"])


@router.get("/polls")
async def list_polls(limit: int = 20, rt: Runtime = Depends(get_runtime)) -> dict:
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
