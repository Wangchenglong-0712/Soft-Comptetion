"""运维管理接口（管理员专用）：通知 outbox 可观测与手动重试。"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, Query

from app.api.deps import get_runtime
from app.runtime import Runtime

router = APIRouter(prefix="/ops", tags=["ops"])


def _mask_target(channel: str, target: str) -> str:
    text = str(target or "")
    if channel == "feishu_app":
        if len(text) <= 6:
            return text[:2] + "***"
        return text[:4] + "***" + text[-3:]
    # webhook：隐藏 query 里的 key/token 与飞书 hook 路径末段
    masked = re.sub(r"([?&](?:key|access_token|token|secret)=)[^&]+", r"\1***", text)
    masked = re.sub(r"(/open-apis/bot/v2/hook/)[^/?#]+", r"\1***", masked)
    return masked


def _masked_rows(rows: list[dict]) -> list[dict]:
    return [
        {**row, "target": _mask_target(row["channel"], row["target"])}
        for row in rows
    ]


@router.get("/outbox")
def list_outbox(
    limit: int = Query(default=50, ge=1, le=200),
    status: str | None = Query(default=None),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    rows = rt.outbox.list_deliveries(limit=limit, status=status or None)
    return {"deliveries": _masked_rows(rows), "stats": rt.outbox.stats()}


@router.get("/outbox/stats")
def outbox_stats(rt: Runtime = Depends(get_runtime)) -> dict:
    return rt.outbox.stats()


@router.post("/outbox/retry")
def retry_outbox(
    limit: int = Query(default=20, ge=1, le=100),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """管理员手动触发一次到期通知重试（不清空退避时间，只处理已到期记录）。"""
    stats = rt.outbox.retry_due(rt.outbox_senders, limit=limit)
    return {"stats": stats, "outbox": rt.outbox.stats()}


@router.get("/admin-actions")
def list_admin_actions(
    limit: int = Query(default=50, ge=1, le=200),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """具名管理员写操作归属审计（只记录方法与路径，不含请求体/密钥）。"""
    return {"actions": rt.admin_audit.list_recent(limit=limit)}
