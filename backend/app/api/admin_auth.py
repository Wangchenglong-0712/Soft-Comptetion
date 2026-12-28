"""管理员登录路由：口令（+ 可选 TOTP 动态码）换取短时管理员会话令牌。

会话令牌持久化到 admin_sessions（jti），退出登录可立即吊销；TOTP 登录消费时间步防重放。
"""

from __future__ import annotations

import hmac

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import get_runtime, register_auth_failure, require_admin
from app.runtime import Runtime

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
    或 ADMIN_TOTP_SECRET 会使全部既有会话令牌立即失效；POST /api/admin/logout 可立即吊销。
    TOTP 已消费的时间步会被持久化记录，同一动态码不能重复登录。
    """
    token_ok = hmac.compare_digest(str(body.token), str(rt.settings.admin_token))
    if not token_ok:
        allowed = register_auth_failure(rt, request, admin=True)
        if not allowed:
            raise HTTPException(
                status_code=429,
                detail="凭证尝试过于频繁，请稍后再试",
                headers={"Retry-After": "60"},
            )
        raise HTTPException(status_code=401, detail="管理员口令不正确")

    if rt.settings.admin_totp_configured:
        ok, reason = rt.admin_sessions.consume_totp(
            str(rt.settings.admin_totp_secret),
            body.totp,
            window=rt.settings.admin_totp_window,
        )
        if not ok:
            allowed = register_auth_failure(rt, request, admin=True)
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    detail="凭证尝试过于频繁，请稍后再试",
                    headers={"Retry-After": "60"},
                )
            detail = (
                "动态口令（TOTP）已使用，请等待下一次刷新"
                if reason == "replayed"
                else "动态口令（TOTP）不正确或已过期"
            )
            raise HTTPException(status_code=401, detail=detail)

    session = rt.admin_sessions.create(
        rt.settings, actor="admin", ttl_seconds=ADMIN_SESSION_TTL_SECONDS
    )
    return {
        "admin_session_token": session["token"],
        "expires_in_seconds": ADMIN_SESSION_TTL_SECONDS,
        "totp_required": rt.settings.admin_totp_configured,
        "revocable": True,
    }


@router.post("/logout")
def revoke_admin_session(
    rt: Runtime = Depends(get_runtime),
    _: None = Depends(require_admin),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> dict:
    """吊销当前管理员会话令牌（仅 v1 会话令牌可在服务端吊销，立即失效）。"""
    raw = str(x_admin_token or "").strip()
    revoked = rt.admin_sessions.revoke(raw) if raw.startswith("v1.") else False
    return {"revoked": revoked}
