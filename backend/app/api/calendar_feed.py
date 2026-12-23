"""系统日历只读订阅源（webcal / ICS feed）。

链接内嵌只读 token，无需也不接受 X-User-* 头；只能读取该用户的盯守/行程事件，不能修改任何数据。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.api.deps import enforce_rate_limit, get_runtime
from app.runtime import Runtime
from app.services.calendar import build_user_calendar_ics

router = APIRouter(prefix="/calendar", tags=["calendar"])


@router.get("/{token}.ics")
def calendar_feed(
    token: str,
    request: Request,
    rt: Runtime = Depends(get_runtime),
) -> Response:
    """按只读令牌返回该用户的 ICS 订阅内容；无效/已撤销/用户已删除统一 404。"""
    enforce_rate_limit(request, rt, "calendar_feed", limit=120)
    user_id = rt.calendar_subscriptions.resolve(token)
    if not user_id:
        raise HTTPException(status_code=404, detail="日历订阅链接无效或已撤销")
    content = build_user_calendar_ics(rt.session_factory, user_id)
    if content is None:
        raise HTTPException(status_code=404, detail="日历订阅链接无效或已撤销")
    return Response(
        content=content,
        media_type="text/calendar; charset=utf-8",
        headers={
            "Content-Disposition": 'inline; filename="wingwatch.ics"',
            "Cache-Control": "no-store",
        },
    )


__all__ = ["router"]
