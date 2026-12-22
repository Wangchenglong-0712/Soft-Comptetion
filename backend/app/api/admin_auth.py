"""管理员登录路由：口令（+ 可选 TOTP 动态码）换取短时管理员会话令牌。"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import register_auth_failure
from app.runtime import Runtime
from app.api.deps import get_runtime
from app.services.admin_auth import create_admin_session_token, verify_totp

router = APIRouter(prefix="/admin", tags=["admin-auth"])

ADMIN_SESSION_TTL_SECONDS = 12 * 3600


class AdminLoginRequest(BaseModel):
    token: str = Field(min_length=1, max_length=200)
    totp: str | None = Field(default=None, max_length=16)


@router.post("/session")
def create_admin_session(
    body: AdminLoginRequest,
    request: Request,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """校验管理员口令与可选 TOTP 动态码，返回 12 小时会话令牌。

    会话令牌可直接作为 X-Admin-Token / WS 首帧 admin_token 使用；修改 ADMIN_TOKEN
    或 ADMIN_TOTP_SECRET 会使全部既有会话令牌立即失效。
    """
    token_ok = hmac.compare_digest(str(body.token), str(rt.settings.admin_token))
    totp_ok = True
    if rt.settings.admin_totp_configured:
        totp_ok = verify_totp(
            str(rt.settings.admin_totp_secret),
            body.totp,
            window=rt.settings.admin_totp_window,
        )
    if not (token_ok and totp_ok):
        allowed = register_auth_failure(rt, request, admin=True)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="凭证尝试过于频繁，请稍后再试",
                headers={"Retry-After": "60"},
            )
        detail = "管理员口令不正确"
        if token_ok and not totp_ok:
            detail = "动态口令（TOTP）不正确或已过期"
        raise HTTPException(status_code=401, detail=detail)
    session_token = create_admin_session_token(
        rt.settings, ttl_seconds=ADMIN_SESSION_TTL_SECONDS
    )
    return {
        "admin_session_token": session_token,
        "expires_in_seconds": ADMIN_SESSION_TTL_SECONDS,
        "totp_required": rt.settings.admin_totp_configured,
    }
