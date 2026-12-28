"""路由依赖与权限：运行时取得 + 管理员/用户身份校验。

架构约定（两端分离）：
- 用户端（/u）：首次访问注册匿名身份，凭 X-User-Id + X-User-Secret 只看/只操作自己的数据；
- 管理员端（/admin）：看全部用户数据与演示工具，需请求头 X-Admin-Token 或 WS 首帧 admin_token；
- 按 id 访问资源时：管理员放行，普通用户只能访问自己的资源，他人资源按 404 处理（不泄露是否存在）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder
from app.runtime import Runtime
from app.services.admin_auth import admin_actor_for_token
from app.services.ai_quota import AIQuotaExceeded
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
    actor: str | None = None


def resolve_admin_actor(rt: Runtime, token: str | None, totp: str | None = None) -> str | None:
    """解析管理员身份：v1 会话令牌走数据库吊销校验，其余走口令/具名令牌 + TOTP 防重放。"""
    raw = str(token or "").strip()
    if raw.startswith("v1."):
        return rt.admin_sessions.verify(rt.settings, raw)
    actor = admin_actor_for_token(rt.settings, raw or None, totp)
    if actor is None:
        return None
    if rt.settings.admin_totp_configured:
        ok, _ = rt.admin_sessions.consume_totp(
            str(rt.settings.admin_totp_secret),
            totp,
            window=rt.settings.admin_totp_window,
        )
        if not ok:
            return None
    return actor


def token_is_admin(rt: Runtime, token: str | None, totp: str | None = None) -> bool:
    """管理员凭证校验：支持会话令牌、主管理员口令或具名管理员令牌（配置 TOTP 后需动态码）。"""
    return resolve_admin_actor(rt, token, totp) is not None


def register_auth_failure(
    rt: Runtime,
    request: Request | None = None,
    *,
    peer: str | None = None,
    forwarded_for: str | None = None,
    admin: bool = False,
) -> bool:
    """记录一次认证失败并检查限流；返回 False 表示已超过失败上限。

    admin=True 时额外检查全局限流桶（防多 IP 分布式猜解管理端口令）。
    """
    if request is not None:
        peer = request.client.host if request.client else "unknown"
        forwarded_for = request.headers.get("X-Forwarded-For")
    host = resolve_client_ip(peer, forwarded_for, rt.settings.trusted_proxies)
    allowed = rt.rate_limiter.allow(
        f"auth_fail:{host}",
        limit=rt.settings.auth_failure_limit_per_minute,
        window_seconds=60.0,
    )
    if admin:
        global_allowed = rt.rate_limiter.allow(
            "auth_fail:admin_global",
            limit=rt.settings.admin_auth_failure_limit_per_minute,
            window_seconds=60.0,
        )
        allowed = allowed and global_allowed
    return allowed


def _raise_if_auth_locked(rt: Runtime, request: Request, *, admin: bool = False) -> None:
    if not register_auth_failure(rt, request, admin=admin):
        raise HTTPException(
            status_code=429,
            detail="凭证尝试过于频繁，请稍后再试",
            headers={"Retry-After": "60"},
        )


def get_auth(
    request: Request,
    rt: Runtime = Depends(get_runtime),
    x_admin_token: str | None = Header(default=None, alias="X-Admin-Token"),
    x_admin_totp: str | None = Header(default=None, alias="X-Admin-TOTP"),
    x_user_id: str | None = Header(default=None, alias="X-User-Id"),
    x_user_secret: str | None = Header(default=None, alias="X-User-Secret"),
) -> AuthContext:
    """解析调用方身份：管理员口令（+可选 TOTP）优先，其次用户 ID+口令；失败尝试独立限流。"""
    if x_admin_token:
        actor = resolve_admin_actor(rt, x_admin_token, x_admin_totp)
        if actor is not None:
            request.state.admin_actor = actor
            return AuthContext(is_admin=True, authenticated=True, actor=actor)
        _raise_if_auth_locked(rt, request, admin=True)
    uid = (x_user_id or "").strip()
    if uid and x_user_secret:
        if rt.user_service.verify(uid, x_user_secret):
            return AuthContext(user_id=uid, authenticated=True)
        _raise_if_auth_locked(rt, request)
    return AuthContext()


def enforce_ai_quota(rt: Runtime, user_id: str | None, request: Request | None = None) -> None:
    """单用户每日云端 AI 调用上限（成本护栏 + 原子预留）；超限返回 429。

    携带 request 时把预留 token 记在 request.state，由响应中间件统一释放；
    仅本地 AI 策略下不占用云端配额。
    """
    call_limit = int(getattr(rt.settings, "ai_daily_cloud_call_limit", 0) or 0)
    token_limit = int(getattr(rt.settings, "ai_daily_cloud_token_limit", 0) or 0)
    if (call_limit <= 0 and token_limit <= 0) or not user_id:
        return
    if not rt.ai_policy.cloud_allowed(user_id):
        return
    try:
        token = rt.ai_quota.reserve(user_id)
    except AIQuotaExceeded as exc:
        if exc.kind == "tokens":
            detail = (
                f"今日云端 AI token 用量已达上限（{exc.limit} tokens/日）；"
                "可开启「仅本地 AI」继续离线使用，或明日再试"
            )
        else:
            detail = (
                f"今日云端 AI 调用已达上限（{exc.limit} 次/日）；"
                "可开启「仅本地 AI」继续离线使用，或明日再试"
            )
        raise HTTPException(
            status_code=429,
            detail=detail,
            headers={"Retry-After": "3600"},
        ) from exc
    if token and request is not None:
        tokens = getattr(request.state, "ai_quota_tokens", None)
        if tokens is None:
            tokens = []
            request.state.ai_quota_tokens = tokens
        tokens.append(token)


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
    x_admin_totp: str | None = Header(default=None, alias="X-Admin-TOTP"),
) -> None:
    """管理员专用接口的依赖：口令/TOTP 不对直接 401；连续失败按 IP + 全局双限流 429。"""
    actor = resolve_admin_actor(rt, x_admin_token, x_admin_totp)
    if actor is None:
        if x_admin_token:
            _raise_if_auth_locked(rt, request, admin=True)
        raise HTTPException(status_code=401, detail="需要管理员口令（X-Admin-Token）")
    request.state.admin_actor = actor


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
