"""运维探针：/health 存活探针（保持原契约）与 /ready 就绪探针（数据库/迁移/配置告警）。"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, PlainTextResponse
from sqlalchemy import text

from app import __version__
from app.api.deps import get_runtime, require_admin
from app.diagnostics import collect_config_warnings
from app.migrations import LATEST_VERSION, current_schema_version, pending_versions
from app.runtime import Runtime
from app.services.retention import database_size_bytes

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


@router.get("/metrics", include_in_schema=False, dependencies=[Depends(require_admin)])
def metrics(request: Request, rt: Runtime = Depends(get_runtime)) -> PlainTextResponse:
    """Prometheus 文本指标：HTTP 请求、WS 连接、outbox、数据源状态等（不含密钥/用户数据）。"""
    registry = getattr(request.app.state, "metrics", None)
    lines: list[str] = []
    if registry is not None:
        lines.append(registry.render_prometheus().rstrip())
    lines.append("# TYPE wingwatch_up gauge")
    lines.append("wingwatch_up 1")
    roles = rt.ws_manager.roles()
    lines.append("# TYPE wingwatch_ws_connections gauge")
    lines.append(f'wingwatch_ws_connections{{role="admin"}} {roles.get("admin", 0)}')
    lines.append(f'wingwatch_ws_connections{{role="user"}} {roles.get("user", 0)}')
    outbox_stats = rt.outbox.stats()
    lines.append("# TYPE wingwatch_outbox_deliveries gauge")
    for status, count in outbox_stats.items():
        if status == "total":
            continue
        lines.append(f'wingwatch_outbox_deliveries{{status="{status}"}} {count}')
    health = rt.source_health.status()
    lines.append("# TYPE wingwatch_source_health_state gauge")
    lines.append(
        f'wingwatch_source_health_state{{source="{health.get("source", "flyai")}",'
        f'state="{health.get("state", "closed")}"}} 1'
    )
    lines.append("# TYPE wingwatch_real_flight_enabled gauge")
    lines.append(f"wingwatch_real_flight_enabled {1 if rt.real_flight_poller is not None else 0}")
    lines.append("# TYPE wingwatch_ai_local_model_available gauge")
    lines.append(
        f"wingwatch_ai_local_model_available {1 if rt.local_ai.available else 0}"
    )
    db_bytes = database_size_bytes(rt.settings.database_url)
    lines.append("# TYPE wingwatch_db_size_bytes gauge")
    lines.append(f"wingwatch_db_size_bytes {db_bytes}")
    warn_bytes = int(rt.settings.retention_db_warn_mb) * 1024 * 1024
    lines.append("# TYPE wingwatch_db_capacity_warning gauge")
    lines.append(f"wingwatch_db_capacity_warning {1 if db_bytes > warn_bytes else 0}")
    lines.append("# TYPE wingwatch_retention_auto_enabled gauge")
    lines.append(f"wingwatch_retention_auto_enabled {1 if rt.settings.retention_auto_enabled else 0}")
    db_bytes = database_size_bytes(rt.settings.database_url)
    lines.append("# TYPE wingwatch_db_size_bytes gauge")
    lines.append(f"wingwatch_db_size_bytes {db_bytes}")
    warn_bytes = int(rt.settings.retention_db_warn_mb) * 1024 * 1024
    lines.append("# TYPE wingwatch_db_capacity_warning gauge")
    lines.append(f"wingwatch_db_capacity_warning {1 if db_bytes > warn_bytes else 0}")
    lines.append("# TYPE wingwatch_retention_auto_enabled gauge")
    lines.append(f"wingwatch_retention_auto_enabled {1 if rt.settings.retention_auto_enabled else 0}")
    poller = rt.real_flight_poller
    parse_failures = 0
    if poller is not None:
        source = getattr(poller, "_source", None)
        parse_failures = int(getattr(source, "parse_failures", 0) or 0)
    lines.append("# TYPE wingwatch_source_parse_failures_total counter")
    lines.append(f"wingwatch_source_parse_failures_total {parse_failures}")
    return PlainTextResponse(
        "\n".join(lines) + "\n",
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )
