"""外部渠道入站回调路由（P1-7 跨应用）：飞书应用机器人事件。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import enforce_rate_limit, get_runtime
from app.runtime import Runtime

router = APIRouter(prefix="/bots", tags=["bots"])


@router.post("/feishu/events")
def feishu_events(
    payload: dict,
    request: Request,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """飞书事件订阅回调：url_verification / 消息事件 → 绑定与对话式委托。"""
    enforce_rate_limit(request, rt, "feishu_bot", limit=120)
    try:
        return rt.channel_bot.handle_feishu_event(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
