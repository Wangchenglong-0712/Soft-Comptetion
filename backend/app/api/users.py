"""用户身份路由：匿名注册（用户端首次打开时调用，无需口令）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import AuthContext, enforce_rate_limit, get_auth, get_runtime
from app.models import User
from app.runtime import Runtime
from app.services.clock import utc_to_local

router = APIRouter(prefix="/users", tags=["users"])


@router.post("/register")
def register_user(request: Request, rt: Runtime = Depends(get_runtime)) -> dict:
    """创建匿名用户，返回 user_id 与 user_secret（明文只返回这一次，请妥善保存）。"""
    enforce_rate_limit(
        request, rt, "register", limit=rt.settings.register_rate_limit_per_minute
    )
    user_id, secret = rt.user_service.register()
    return {"user_id": user_id, "user_secret": secret}


@router.get("/me")
def current_user(
    auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """校验当前用户凭证并返回身份摘要（用于身份恢复码导入前验证）。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要有效用户凭证")
    with rt.session_factory() as session:
        user = session.get(User, auth.user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="用户不存在或凭证无效")
        created = utc_to_local(user.created_at).strftime("%Y-%m-%d %H:%M")
    return {"user_id": user.id, "created_at_local": created}
