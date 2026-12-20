"""路由依赖与权限：运行时取得 + 管理员端鉴权。

架构约定（两端分离）：
- 用户端（/u）：按 user_id 只看自己的委托/卡片/提醒，不需要口令；
- 管理员端（/admin）：看全部用户数据与演示工具，需请求头 X-Admin-Token 或 WS admin_token。
"""

from __future__ import annotations

import hmac

from fastapi import Depends, Header, HTTPException, Request

from app.runtime import Runtime


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


def token_is_admin(rt: Runtime, token: str | None) -> bool:
    """常量时间比较管理员口令。"""
    if not token:
        return False
    return hmac.compare_digest(str(token), str(rt.settings.admin_token))


def require_admin(
    rt: Runtime = Depends(get_runtime),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """管理员专用接口的依赖：口令不对直接 401。"""
    if not token_is_admin(rt, x_admin_token):
        raise HTTPException(status_code=401, detail="需要管理员口令（X-Admin-Token）")


def require_admin_or_scoped(
    rt: Runtime,
    user_id: str | None,
    x_admin_token: str | None,
) -> None:
    """列表类接口：带 user_id 是用户端（只看自己）；不带 user_id 是管理员端（看全部，需口令）。"""
    if user_id:
        return
    if not token_is_admin(rt, x_admin_token):
        raise HTTPException(status_code=401, detail="查看全部数据需要管理员口令；用户端请带 user_id")
