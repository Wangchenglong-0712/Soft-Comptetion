"""回执路由：看板审计视图。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from sqlalchemy import select

from app.api.deps import get_runtime
from app.api.serialize import receipt_out
from app.models import Receipt
from app.runtime import Runtime

router = APIRouter(prefix="/receipts", tags=["receipts"])


@router.get("")
async def list_receipts(limit: int = 30, rt: Runtime = Depends(get_runtime)) -> dict:
    limit = max(1, min(limit, 100))
    with rt.session_factory() as session:
        receipts = session.scalars(
            select(Receipt).order_by(Receipt.id.desc()).limit(limit)
        ).all()
        return {"receipts": [receipt_out(r) for r in receipts]}
