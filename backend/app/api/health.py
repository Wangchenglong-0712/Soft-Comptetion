"""运维探针：/health 存活探针（保持原契约）与 /ready 就绪探针（数据库/迁移/配置告警）。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app import __version__
from app.api.deps import get_runtime
from app.diagnostics import collect_config_warnings
from app.migrations import LATEST_VERSION, current_schema_version, pending_versions
from app.runtime import Runtime

logger = logging.getLogger(__name__)

router = APIRouter(tags=["ops"])


@router.get("/health")
def health() -> dict[str, str]:
    """存活探针（liveness）：不访问数据库，供负载均衡/进程守护使用。"""
    return {"status": "ok", "service": "wingwatch"}


@router.get("/ready")
def ready(rt: Runtime = Depends(get_runtime)):
    """就绪探针（readiness）：数据库可达、迁移已到最新；附配置告警但不泄露密钥。"""
    checks = {"database": "ok", "schema": "ok"}
    schema_version = None
    pending: list[str] = []
    try:
        with rt.session_factory() as session:
            session.execute(text("SELECT 1"))
            bind = session.get_bind()
            schema_version = current_schema_version(bind)
            pending = pending_versions(bind)
        if schema_version is None:
            checks["schema"] = "missing"
        elif pending:
            checks["schema"] = "pending"
    except Exception:  # noqa: BLE001  # 就绪探针必须返回明确 503 而非抛 500
        logger.exception("readiness check failed: database")
        checks["database"] = "error"
        checks["schema"] = "unknown"
    ready_ok = checks["database"] == "ok" and checks["schema"] == "ok"
    payload = {
        "status": "ready" if ready_ok else "not_ready",
        "service": "wingwatch",
        "version": __version__,
        "schema_version": schema_version,
        "latest_schema_version": LATEST_VERSION,
        "pending_migrations": pending,
        "checks": checks,
        "real_flight_ready": rt.real_flight_poller is not None,
        "background_sweeper_enabled": bool(rt.settings.background_sweeper_enabled),
        "warnings": collect_config_warnings(rt.settings),
    }
    if not ready_ok:
        return JSONResponse(status_code=503, content=payload)
    return payload
