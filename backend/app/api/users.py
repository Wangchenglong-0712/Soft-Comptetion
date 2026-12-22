"""用户身份路由：匿名注册（用户端首次打开时调用，无需口令）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, field_validator

from app.api.deps import AuthContext, enforce_rate_limit, get_auth, get_runtime
from app.models import User
from app.runtime import Runtime
from app.services.clock import utc_to_local

router = APIRouter(prefix="/users", tags=["users"])


class TransferClaimRequest(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    label: str = Field(default="", max_length=64)

    @field_validator("code")
    @classmethod
    def _normalize_code(cls, value: str) -> str:
        cleaned = value.strip().upper()
        if not cleaned:
            raise ValueError("迁移码不能为空")
        return cleaned


def _require_user(auth: AuthContext) -> str:
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要有效用户凭证")
    return auth.user_id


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
    user_id = _require_user(auth)
    with rt.session_factory() as session:
        user = session.get(User, user_id)
        if user is None:
            raise HTTPException(status_code=401, detail="用户不存在或凭证无效")
        created = utc_to_local(user.created_at).strftime("%Y-%m-%d %H:%M")
    return {"user_id": user.id, "created_at_local": created}


@router.post("/transfer/code")
def create_transfer_code(
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """已登录设备生成一次性迁移码，供新设备恢复同一匿名身份（10 分钟、一次性）。"""
    user_id = _require_user(auth)
    enforce_rate_limit(request, rt, "transfer_code", limit=20)
    try:
        result = rt.user_service.create_transfer_code(user_id)
    except LookupError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    return {"transfer_code": result}


@router.post("/transfer/claim")
def claim_transfer_code(
    body: TransferClaimRequest,
    request: Request,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """新设备凭迁移码换取独立设备令牌，返回 user_id + 新 user_secret（旧设备不受影响）。"""
    enforce_rate_limit(request, rt, "transfer_claim", limit=20)
    claimed = rt.user_service.claim_transfer_code(body.code, label=body.label)
    if claimed is None:
        raise HTTPException(status_code=400, detail="迁移码无效、已过期或已使用")
    user_id, secret = claimed
    return {"user_id": user_id, "user_secret": secret}
