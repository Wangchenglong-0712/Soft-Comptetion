"""路由依赖与权限：运行时取得 + 管理员/用户身份校验。

架构约定（两端分离）：
- 用户端（/u）：首次访问注册匿名身份，凭 X-User-Id + X-User-Secret 只看/只操作自己的数据；
- 管理员端（/admin）：看全部用户数据与演示工具，需请求头 X-Admin-Token 或 WS 首帧 admin_token；
- 按 id 访问资源时：管理员放行，普通用户只能访问自己的资源，他人资源按 404 处理（不泄露是否存在）。
"""

from __future__ import annotations

import hmac
import logging
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder
from app.runtime import Runtime
from app.services.client_ip import resolve_client_ip

logger = logging.getLogger(__name__)


def get_runtime(request: Request) -> Runtime:
    return request.app.state.runtime


@dataclass(frozen=True)
class AuthContext:
    """一次请求的调用方身份：管理员 / 已注册用户 / 匿名。"""

    is_admin: bool = False
    user_id: str | None = None
    authenticated: bool = False


def token_is_admin(rt: Runtime, token: str | None) -> bool:
    """常量时间比较管理员口令。"""
    if not token:
        return False
    return hmac.compare_digest(str(token), str(rt.settings.admin_token))


def register_auth_failure(
    rt: Runtime,
    request: Request | None = None,
    *,
    peer: str | None = None,
    forwarded_for: str | None = None,
) -> bool:
    """记录一次认证失败并检查限流；返回 False 表示该 IP 已超过失败上限。"""
    if request is not None:
        peer = request.client.host if request.client else "unknown"
        forwarded_for = request.headers.get("X-Forwarded-For")
    host = resolve_client_ip(peer, forwarded_for, rt.settings.trusted_proxies)
    return rt.rate_limiter.allow(
        f"auth_fail:{host}",
        limit=rt.settings.auth_failure_limit_per_minute,
        window_seconds=60.0,
    )


def _raise_if_auth_locked(rt: Runtime, request: Request) -> None:
    if not register_auth_failure(rt, request):
        raise HTTPException(
            status_code=429,
            detail="凭证尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )


def get_auth(
    request: Request,
    rt: Runtime = Depends(get_runtime),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_user_secret: str | None = Header(default=None, alias="X-User-Secret"),
) -> AuthContext:
    """解析调用方身份：管理员口令优先，其次用户 ID+口令；失败尝试独立限流。"""
    if x_admin_token:
        if token_is_admin(rt, x_admin_token):
            return AuthContext(is_admin=True, authenticated=True)
        _raise_if_auth_locked(rt, request)
    uid = (x_user_id or "").strip()
    if uid and x_user_secret:
        if rt.user_service.verify(uid, x_user_secret):
            return AuthContext(user_id=uid, authenticated=True)
        _raise_if_auth_locked(rt, request)
    return AuthContext()


def enforce_rate_limit(
    request: Request, rt: Runtime, bucket: str, *, limit: int, window_seconds: float = 60.0
) -> None:
    """按「场景 + 客户端 IP」限流，超限返回 429；仅信任配置的反向代理转发头。"""
    peer = request.client.host if request.client else "unknown"
    host = resolve_client_ip(
        peer,
        request.headers.get("X-Forwarded-For"),
        rt.settings.trusted_proxies,
    )
    if not rt.rate_limiter.allow(f"{bucket}:{host}", limit=limit, window_seconds=window_seconds):
        raise HTTPException(
            status_code=429,
            detail="操作太频繁，请稍后再试",
            headers={"Retry-After": str(int(window_seconds))},
        )


def require_admin(
    request: Request,
    rt: Runtime = Depends(get_runtime),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
) -> None:
    """管理员专用接口的依赖：口令不对直接 401；连续失败按 IP 限流 429。"""
    if not token_is_admin(rt, x_admin_token):
        if x_admin_token:
            _raise_if_auth_locked(rt, request)
        raise HTTPException(status_code=401, detail="需要管理员口令（X-Admin-Token）")


def require_admin_or_scoped(
    rt: Runtime,
    user_id: str | None,
    auth: AuthContext,
) -> None:
    """列表类接口：管理员看全部（不带 user_id）；用户带 user_id 时须凭有效用户凭证看自己。"""
    if auth.is_admin:
        return
    if not user_id:
        raise HTTPException(status_code=401, detail="查看全部数据需要管理员口令；用户端请带 user_id")
    if not auth.authenticated:
        raise HTTPException(
            status_code=401,
            detail="查看该用户的数据需要有效用户凭证（X-User-Id / X-User-Secret）",
        )
    if auth.user_id != user_id:
        raise HTTPException(status_code=403, detail="只能查看自己的数据")


def ensure_owner_or_admin(auth: AuthContext, owner_user_id: str | None) -> None:
    """按 id 访问资源：匿名 401；非本人按 404 处理（避免枚举探测他人数据）；管理员放行。"""
    if auth.is_admin:
        return
    if not auth.authenticated:
        raise HTTPException(
            status_code=401,
            detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
        )
    if not owner_user_id or auth.user_id != owner_user_id:
        raise HTTPException(status_code=404, detail="资源不存在")


def load_owned_order(rt: Runtime, order_id: int, auth: AuthContext) -> DelegationOrder:
    """按 id 取委托单并校验归属：不存在 404，非本人（非管理员）也按 404 处理。"""
    with rt.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise HTTPException(status_code=404, detail=f"委托单不存在: #{order_id}")
        ensure_owner_or_admin(auth, order.user_id)
        session.expunge(order)
        return order


def trigger_trip_reminder(rt: Runtime, order: DelegationOrder) -> None:
    """成交后立即触发提醒助手（仅已成交机票单；失败只记日志，不影响确认/付款主链路）。"""
    if order.category is not OrderCategory.FLIGHT or order.status is not OrderStatus.EXECUTED:
        return
    try:
        rt.reminder_assistant.on_trip_booked(order.id)
    except Exception:  # noqa: BLE001  # 提醒失败绝不影响成交结果
        logger.exception("触发出行提醒失败（忽略）: order=%s", order.id)
