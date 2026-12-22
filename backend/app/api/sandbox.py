"""手机端演示沙箱：独立 demo_ 身份 + Mock 事件，与真实 live_only 用户数据完全隔离。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import AuthContext, enforce_rate_limit, get_auth, get_runtime
from app.runtime import Runtime
from app.services.demo_sandbox import reset_demo_data, seed_orders_for_user, session_payload
from app.services.live_mode import is_demo_user_id

router = APIRouter(prefix="/sandbox", tags=["sandbox"])


@contextmanager
def _poll_guard(rt: Runtime) -> Iterator[None]:
    poller = rt.real_flight_poller
    if poller is not None:
        with poller.exclusive():
            yield
    else:
        yield


@router.post("/session")
def create_sandbox_session(
    request: Request,
    mock_categories: bool = False,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """创建演示沙箱身份并预置 3 条 Mock 演示委托（不触碰真实用户数据）。

    mock_categories=true 时额外预置展览退票/餐厅空位 2 条跨品类 Mock 委托。
    """
    enforce_rate_limit(
        request, rt, "register", limit=rt.settings.register_rate_limit_per_minute
    )
    user_id, secret = rt.user_service.register_demo()
    with _poll_guard(rt):
        order_ids, history_count = seed_orders_for_user(
            rt, user_id, include_mock_categories=mock_categories
        )
    return {
        **session_payload(user_id, secret, order_ids),
        "history_offers": history_count,
        "mock_categories": bool(mock_categories),
    }


@router.post("/reset")
def reset_sandbox_session(
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """当前演示身份重置并重新预置 3 条演示委托（保留凭证，不影响真实用户）。"""
    if not auth.authenticated or not auth.user_id or not is_demo_user_id(auth.user_id):
        raise HTTPException(status_code=403, detail="仅演示沙箱身份可重置演示数据")
    enforce_rate_limit(request, rt, "sandbox_reset", limit=20)
    with _poll_guard(rt):
        reset_demo_data(rt, owner_ids=[auth.user_id], delete_users=False)
        order_ids, history_count = seed_orders_for_user(rt, auth.user_id)
    return {
        "status": "reset",
        "order_ids": order_ids,
        "history_offers": history_count,
    }
