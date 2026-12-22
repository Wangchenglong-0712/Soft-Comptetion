"""回执路由：审计视图与审计链校验。

列表按角色：带 user_id + 用户凭证 = 用户端只看自己的回执；管理员 = 看全部。
审计链一键核验（/receipts/verify）仅管理员可用。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import (
    AuthContext,
    get_auth,
    get_runtime,
    require_admin,
    require_admin_or_scoped,
)
from app.api.serialize import receipt_out
from app.models import DelegationOrder, Receipt
from app.runtime import Runtime

router = APIRouter(prefix="/receipts", tags=["receipts"])


@router.get("/verify")
def verify_all_receipts(
    _: None = Depends(require_admin), rt: Runtime = Depends(get_runtime)
) -> dict:
    """管理员一键核验全部委托单（含系统匿名清理审计）的回执链。"""
    return rt.audit_chain.verify_all()


@router.get("")
def list_receipts(
    limit: int = 30,
    offset: int = Query(default=0, ge=0),
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    require_admin_or_scoped(rt, user_id, auth)
    limit = max(1, min(limit, 100))
    filters = []
    if user_id:
        filters.append(DelegationOrder.user_id == user_id)
    with rt.session_factory() as session:
        total_stmt = select(func.count()).select_from(Receipt)
        stmt = select(Receipt)
        if user_id:
            total_stmt = total_stmt.join(DelegationOrder, Receipt.order_id == DelegationOrder.id)
            stmt = stmt.join(DelegationOrder, Receipt.order_id == DelegationOrder.id)
        total_stmt = total_stmt.where(*filters)
        total = int(session.scalar(total_stmt) or 0)
        stmt = stmt.where(*filters).order_by(Receipt.id.desc()).offset(offset).limit(limit)
        receipts = session.scalars(stmt).all()
        return {
            "receipts": [receipt_out(r) for r in receipts],
            "total": total,
            "limit": limit,
            "offset": offset,
        }
