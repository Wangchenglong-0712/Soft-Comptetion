"""用户身份路由：匿名注册（用户端首次打开时调用，无需口令）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request

from app.api.deps import enforce_rate_limit, get_runtime
from app.runtime import Runtime

router = APIRouter(prefix="/users", tags=["users"])


@router.post("/register")
def register_user(request: Request, rt: Runtime = Depends(get_runtime)) -> dict:
    """创建匿名用户，返回 user_id 与 user_secret（明文只返回这一次，请妥善保存）。"""
    enforce_rate_limit(
        request, rt, "register", limit=rt.settings.register_rate_limit_per_minute
    )
    user_id, secret = rt.user_service.register()
    return {"user_id": user_id, "user_secret": secret}
