"""家庭/搭子共享委托路由（P2-3）：邀请码、成员偏好、共识应用与决策卡投票。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, get_auth, get_runtime, load_owned_order
from app.runtime import Runtime
from app.services.shared_delegation import ShareError, SharePermissionError

router = APIRouter(tags=["shares"])


class JoinRequest(BaseModel):
    code: str = Field(min_length=4, max_length=16)
    display_name: str = Field(min_length=1, max_length=20)
    preferences: dict | None = None


class MemberUpdateRequest(BaseModel):
    display_name: str | None = Field(default=None, max_length=20)
    preferences: dict | None = None


class VoteRequest(BaseModel):
    vote: str = Field(pattern="^(agree|wait)$")


def _require_user(auth: AuthContext) -> str:
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证（X-User-Id / X-User-Secret）")
    return auth.user_id


def _raise_share(exc: Exception) -> None:
    if isinstance(exc, SharePermissionError):
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if isinstance(exc, LookupError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, ShareError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    raise exc


@router.post("/orders/{order_id}/share")
def create_order_share(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """发起人开启共享委托并获取邀请码（管理员也可代为开启）。"""
    order = load_owned_order(rt, order_id, auth)
    owner_id = order.user_id if auth.is_admin else _require_user(auth)
    try:
        return {"share": rt.shared_delegation.create_share(order_id, owner_id)}
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.get("/orders/{order_id}/share")
def get_order_share(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """发起人、已加入成员或管理员可查看共享详情。"""
    if not auth.is_admin:
        if not auth.authenticated or not auth.user_id:
            raise HTTPException(status_code=401, detail="需要用户凭证")
        viewer = auth.user_id
    else:
        viewer = ""
    try:
        return {"share": rt.shared_delegation.get_share_for_order(order_id, viewer, is_admin=auth.is_admin)}
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.post("/orders/{order_id}/share/apply")
def apply_order_share(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    order = load_owned_order(rt, order_id, auth)
    owner_id = order.user_id if auth.is_admin else _require_user(auth)
    try:
        return rt.shared_delegation.apply_consensus(order_id, owner_id)
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.delete("/orders/{order_id}/share")
def close_order_share(
    order_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    order = load_owned_order(rt, order_id, auth)
    owner_id = order.user_id if auth.is_admin else _require_user(auth)
    try:
        return rt.shared_delegation.close_share(order_id, owner_id)
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.get("/shares")
def list_my_shares(
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    user_id = _require_user(auth)
    return rt.shared_delegation.list_for_user(user_id)


@router.post("/shares/join")
def join_share(
    body: JoinRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    user_id = _require_user(auth)
    try:
        return {"share": rt.shared_delegation.join(body.code, user_id, body.display_name, body.preferences)}
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.get("/shares/{code}")
def get_share(
    code: str,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    viewer = auth.user_id if (auth.authenticated and auth.user_id) else ""
    if not auth.is_admin and not viewer:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    try:
        return {"share": rt.shared_delegation.get_share_by_code(code, viewer, is_admin=auth.is_admin)}
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.patch("/shares/{code}/me")
def update_share_member(
    code: str,
    body: MemberUpdateRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    user_id = _require_user(auth)
    try:
        return {
            "share": rt.shared_delegation.update_member(
                code, user_id, prefs=body.preferences, display_name=body.display_name
            )
        }
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.post("/shares/{code}/leave")
def leave_share(
    code: str,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    user_id = _require_user(auth)
    try:
        return {"share": rt.shared_delegation.leave(code, user_id)}
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)


@router.post("/shares/{code}/cards/{card_id}/vote")
def vote_share_card(
    code: str,
    card_id: int,
    body: VoteRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    user_id = _require_user(auth)
    try:
        return rt.shared_delegation.vote(code, user_id, card_id, body.vote)
    except Exception as exc:  # noqa: BLE001
        _raise_share(exc)
