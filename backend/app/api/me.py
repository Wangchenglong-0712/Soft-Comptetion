"""用户数据主权路由：「我的数据」导出（JSON 审计包）与删除（需二次确认）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.api.deps import AuthContext, get_auth, get_runtime
from app.runtime import Runtime

router = APIRouter(prefix="/me", tags=["me"])


class DeleteMyDataRequest(BaseModel):
    confirm: bool = False


def _resolve_target_user(auth: AuthContext, user_id: str | None) -> str:
    """普通用户只能导出/删除自己；管理员必须显式指定 user_id。"""
    if auth.is_admin:
        if not user_id:
            raise HTTPException(status_code=400, detail="管理员操作 /api/me 需指定 user_id")
        return user_id
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(
            status_code=401,
            detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
        )
    if user_id and user_id != auth.user_id:
        raise HTTPException(status_code=403, detail="只能操作自己的数据")
    return auth.user_id


@router.get("/export")
def export_my_data(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """导出当前用户全部数据的 JSON 审计包（含回执审计链与规范化 JSON 的 sha256 摘要）。"""
    target = _resolve_target_user(auth, user_id)
    try:
        return rt.audit_chain.export_user(target)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.delete("/data")
def delete_my_data(
    confirm: bool = False,
    user_id: str | None = None,
    body: DeleteMyDataRequest | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """删除当前用户全部业务数据（需 confirm=true 二次确认），并写一条匿名清理审计回执。"""
    target = _resolve_target_user(auth, user_id)
    confirmed = bool(confirm or (body is not None and body.confirm))
    if not confirmed:
        raise HTTPException(
            status_code=400,
            detail="删除不可恢复，需要二次确认：请传入 confirm=true（请求体或查询参数）",
        )
    try:
        return rt.audit_chain.delete_user_data(target)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
