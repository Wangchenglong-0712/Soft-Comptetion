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
        "flight_secondary_source_enabled": bool(
            rt.settings.flight_secondary_source_enabled and rt.settings.flight_secondary_source_url
        ),
        "flight_source_chain": getattr(rt.real_flight_poller, "_source", None).stats()
        if rt.real_flight_poller is not None
        and hasattr(getattr(rt.real_flight_poller, "_source", None), "stats")
        else None,
        "interval_seconds": rt.settings.real_flight_interval_seconds,
        "source": health["source"],
        "source_state": health["state"],
        "source_last_success_at_local": health["last_success_at_local"],
        "source_consecutive_failures": health["consecutive_failures"],
        # AI+ 能力摘要（不泄露密钥）：前端用于展示云端/本地端侧降级状态
        "ai_cloud_available": bool(rt.settings.deepseek_api_key and rt.settings.ai_assistant_enabled),
        "ai_local_model_available": rt.local_ai.available,
        "ai_local_model": rt.local_ai.info().get("version"),
        "ai_vision_available": rt.vision is not None,
        "ai_vision_model": rt.settings.ai_vision_model if rt.vision is not None else None,
        "weather_available": bool(rt.settings.gaode_api_key),
        "public_data": rt.intel.status(),
        "ai_forecast_enabled": bool(rt.settings.ai_forecast_enabled),
        "ai_trip_plan_enabled": bool(rt.settings.ai_trip_plan_enabled),
        "ai_preference_enabled": bool(rt.settings.ai_preference_enabled),
        "ai_shared_delegation_enabled": bool(rt.settings.ai_shared_delegation_enabled),
        "feishu_bot_configured": bool(rt.feishu_client.configured),
    }
