"""公开运行状态：用户端展示真实数据源是否就绪（不泄露任何密钥/管理信息）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_runtime
from app.runtime import Runtime

router = APIRouter(tags=["status"])


@router.get("/status")
def service_status(rt: Runtime = Depends(get_runtime)) -> dict:
    health = rt.source_health.status()
    poller_ready = rt.real_flight_poller is not None
    return {
        "live_only": True,
        "real_flight_enabled": bool(rt.settings.real_flight_enabled),
        "real_flight_poller_ready": poller_ready,
        "interval_seconds": rt.settings.real_flight_interval_seconds,
        "source": health["source"],
        "source_state": health["state"],
        "source_last_success_at_local": health["last_success_at_local"],
        "source_consecutive_failures": health["consecutive_failures"],
    }
