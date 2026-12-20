"""回执路由：审计视图。

列表按角色：带 user_id + 用户凭证 = 用户端只看自己的回执；管理员 = 看全部。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy import select

from app.api.deps import AuthContext, get_auth, get_runtime, require_admin_or_scoped
from app.api.serialize import receipt_out
from app.models import DelegationOrder, Receipt
from app.runtime import Runtime

router = APIRouter(prefix="/receipts", tags=["receipts"])


@router.get("")
def list_receipts(
    limit: int = 30,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    require_admin_or_scoped(rt, user_id, auth)
    limit = max(1, min(limit, 100))
    with rt.session_factory() as session:
        stmt = select(Receipt).order_by(Receipt.id.desc()).limit(limit)
        if user_id:
            stmt = (
                stmt.join(DelegationOrder, Receipt.order_id == DelegationOrder.id)
                .where(DelegationOrder.user_id == user_id)
            )
        receipts = session.scalars(stmt).all()
        return {"receipts": [receipt_out(r) for r in receipts]}
