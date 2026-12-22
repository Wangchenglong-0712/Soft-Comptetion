"""交互适配器目录接口（P-04）：展示已注册适配器的方向、启停与能力（不含密钥）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_runtime
from app.runtime import Runtime

router = APIRouter(prefix="/adapters", tags=["adapters"])


@router.get("")
def list_adapters(rt: Runtime = Depends(get_runtime)) -> dict:
    return {"adapters": rt.interaction_adapters.list_metadata()}
