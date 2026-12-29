"""AI 主理值守路由：值守日志/手动值守回合/策略师/购买顾问/管理端 AI 值守室。

权限约定：
- 用户端接口必须携带用户凭证（X-User-Id / X-User-Secret），只能访问自己的委托与数据；
- 管理端「AI 值守室」需要管理员口令；管理员查看个人数据时须显式指定 user_id；
- 所有 AI 修改类建议只返回/保存为待确认方案，必须再调用 accept 由用户确认后才改单。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import (
    AuthContext,
    enforce_ai_quota,
    enforce_rate_limit,
    get_auth,
    get_runtime,
    load_owned_order,
    require_admin,
)
from app.enums import OrderStatus
from app.models import DelegationOrder
from app.runtime import Runtime
from app.services.watch_strategy import StrategyError, StrategyPermissionError

router = APIRouter(tags=["ai-watch"])

_ACTIVE_STATUSES = (
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.AWAITING_PAYMENT,
)


def _target_user(auth: AuthContext, user_id: str | None) -> str:
    if auth.is_admin:
        target = (user_id or "").strip()
        if not target:
            raise HTTPException(status_code=400, detail="管理员查看用户 AI 值守数据需指定 user_id")
        return target
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证（X-User-Id / X-User-Secret）")
    if user_id and user_id != auth.user_id:
        raise HTTPException(status_code=403, detail="只能查看自己的 AI 值守数据")
    return auth.user_id


class WatchRunRequest(BaseModel):
    order_id: int | None = Field(default=None, ge=1)
    user_id: str | None = Field(default=None, max_length=64)


@router.get("/ai/watch/status")
def watch_status(rt: Runtime = Depends(get_runtime)) -> dict:
    return {
        "watch": rt.ai_watch.status(),
        "strategy": rt.watch_strategy.status(),
        "purchase_advisor": rt.purchase_advisor.status(),
        "auto_actions": rt.auto_actions.status() if rt.auto_actions is not None else None,
        "standup": rt.standup.status() if rt.standup is not None else None,
    }


class StandupReplyRequest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    user_id: str | None = Field(default=None, max_length=64)


@router.get("/ai/standup")
def get_standup(
    generate: bool = Query(default=False),
    user_id: str | None = Query(default=None),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """每日 AI 值守站会：聚合简报/值守日志/待确认策略与偏好观察，可对话调整目标。"""
    target = _target_user(auth, user_id)
    return rt.standup.get_today(target, generate_if_missing=generate)


@router.post("/ai/standup/reply")
def standup_reply(
    body: StandupReplyRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """在站会里回复（如「把预算改成 900」「为什么还没蹲到」）：走智能体工具与待确认方案。"""
    target = _target_user(auth, body.user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    if rt.ai_policy.cloud_allowed(target):
        enforce_ai_quota(rt, target, request)
    try:
        return rt.standup.reply(target, body.text)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001  # 智能体错误映射
        from app.services.agent_service import (
            AgentConflictError,
            AgentError,
            AgentNotFoundError,
        )

        if isinstance(exc, AgentNotFoundError):
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if isinstance(exc, AgentConflictError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        if isinstance(exc, AgentError):
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        raise


@router.get("/ai/actions")
def list_ai_actions(
    user_id: str | None = None,
    order_id: int | None = Query(default=None, ge=1),
    status: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=30, ge=1, le=100),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 可逆小代办列表（需在委托「助手代办」授权下产生，均可撤销）。"""
    if auth.is_admin:
        target = (user_id or "").strip() or None
    else:
        target = _target_user(auth, user_id)
    return rt.auto_actions.list_actions(
        user_id=target, order_id=order_id, status=status, limit=limit
    )


@router.post("/ai/actions/{action_id}/undo")
def undo_ai_action(
    action_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """一键撤销 AI 可逆小代办（例如移除自动补充的清单项/丢弃消息草稿）。"""
    if not auth.authenticated and not auth.is_admin:
        raise HTTPException(status_code=401, detail="需要用户凭证（X-User-Id / X-User-Secret）")
    if auth.is_admin and not auth.user_id:
        raise HTTPException(status_code=400, detail="管理员撤销需使用用户凭证或明确用户身份")
    try:
        return rt.auto_actions.undo_action(action_id, user_id=auth.user_id or "")
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:  # noqa: BLE001
        from app.services.ai_auto_actions import AutoActionError

        if isinstance(exc, AutoActionError):
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        raise


@router.get("/ai/watch/logs")
def list_watch_logs(
    user_id: str | None = None,
    order_id: int | None = Query(default=None, ge=1),
    action: str | None = Query(default=None, max_length=32),
    limit: int = Query(default=30, ge=1, le=200),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户端/管理端查看 AI 值守回合日志（透明可审计：看到了什么、判断了什么、为什么没打扰）。"""
    if auth.is_admin:
        target = (user_id or "").strip() or None
    else:
        target = _target_user(auth, user_id)
    return rt.ai_watch.list_logs(user_id=target, order_id=order_id, action=action, limit=limit)


@router.post("/ai/watch/run")
def run_watch_round(
    body: WatchRunRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """手动触发一次 AI 值守回合（只读评估/生成待确认策略建议/写日志；不改单、不确认卡片）。"""
    requested = (body.user_id or "").strip() or None
    if body.order_id is not None:
        order = load_owned_order(rt, body.order_id, auth)
        target = order.user_id
        if requested and requested != target:
            raise HTTPException(status_code=403, detail="user_id 与委托归属不一致")
    else:
        target = _target_user(auth, requested)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    cloud_allowed = rt.ai_policy.cloud_allowed(target)
    if cloud_allowed:
        enforce_ai_quota(rt, target, request)
    if body.order_id is not None:
        log = rt.ai_watch.evaluate_order(
            body.order_id, trigger="manual", allow_cloud=cloud_allowed
        )
        return {"log": log, "logs": [log] if log else []}
    with rt.session_factory() as session:
        order_ids = list(
            session.scalars(
                select(DelegationOrder.id)
                .where(
                    DelegationOrder.user_id == target,
                    DelegationOrder.status.in_(_ACTIVE_STATUSES),
                )
                .order_by(DelegationOrder.id.desc())
                .limit(5)
            ).all()
        )
    logs = []
    for order_id in order_ids:
        try:
            log = rt.ai_watch.evaluate_order(
                int(order_id), trigger="manual", allow_cloud=cloud_allowed
            )
        except Exception as exc:  # noqa: BLE001  # 单个委托失败不影响其余
            logs.append({"order_id": int(order_id), "error": str(exc)[:160]})
            continue
        if log is not None:
            logs.append(log)
    return {"logs": logs}


@router.get("/orders/{order_id}/strategy-plan")
def order_strategy_plan(
    order_id: int,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 盯守策略师：主策略 + 放宽阶梯（历史 What-if 估算）+ 备选对比。只读不改单。

    云端可用且用户未开启「仅本地 AI」时，默认由云端 AI 生成策略解读（数字护栏失败自动降级）。
    """
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    cloud_allowed = rt.ai_policy.cloud_allowed(order.user_id)
    if cloud_allowed:
        enforce_ai_quota(rt, order.user_id, request)
    try:
        plan = rt.watch_strategy.build_plan(
            order_id, use_cloud=cloud_allowed, user_id=order.user_id
        )
    except StrategyError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    proposals = rt.watch_strategy.list_proposals(
        user_id=order.user_id, order_id=order_id, status="pending", limit=5
    )
    plan["pending_proposals"] = proposals["proposals"]
    return {"plan": plan}


@router.get("/orders/{order_id}/strategy/proposals")
def list_strategy_proposals(
    order_id: int,
    status: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=20, ge=1, le=100),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    order = load_owned_order(rt, order_id, auth)
    return rt.watch_strategy.list_proposals(
        user_id=order.user_id, order_id=order_id, status=status, limit=limit
    )


class StrategyOptionRequest(BaseModel):
    option_id: str = Field(min_length=1, max_length=64)


@router.post("/orders/{order_id}/strategy/plan/apply")
def apply_strategy_plan_option(
    order_id: int,
    body: StrategyOptionRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户在前端确认采纳策略师放宽阶梯中的某一项：服务端重算策略并走改单回执。"""
    order = load_owned_order(rt, order_id, auth)
    try:
        return rt.watch_strategy.apply_option(
            order_id, body.option_id, user_id=order.user_id
        )
    except StrategyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except StrategyPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/orders/{order_id}/strategy/proposals")
def create_strategy_proposal(
    order_id: int,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """立即让策略师基于最新等待体检生成一条待确认策略建议（证据不足时不生成）。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    proposal = rt.watch_strategy.generate_adjustment(
        order_id, trigger="manual", user_id=order.user_id
    )
    if proposal is None:
        return {
            "proposal": None,
            "message": "当前委托不在蹲守中，或历史证据不足，暂不生成策略建议（不编造）",
        }
    return {"proposal": proposal}


def _ensure_proposal_owned(
    rt: Runtime, order_id: int, proposal_id: int, order_user_id: str
) -> None:
    rows = rt.watch_strategy.list_proposals(
        user_id=order_user_id, order_id=order_id, limit=100
    )["proposals"]
    if not any(int(item["id"]) == proposal_id for item in rows):
        raise HTTPException(status_code=404, detail="策略建议不存在或不属于该委托")


@router.post("/orders/{order_id}/strategy/proposals/{proposal_id}/accept")
def accept_strategy_proposal(
    order_id: int,
    proposal_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户确认采纳策略建议：按建议 patch 走 OrderService.update_order 改单（留回执）。"""
    order = load_owned_order(rt, order_id, auth)
    _ensure_proposal_owned(rt, order_id, proposal_id, order.user_id)
    try:
        return rt.watch_strategy.resolve_proposal(
            proposal_id, user_id=order.user_id, accept=True
        )
    except StrategyPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except StrategyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post("/orders/{order_id}/strategy/proposals/{proposal_id}/reject")
def reject_strategy_proposal(
    order_id: int,
    proposal_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    order = load_owned_order(rt, order_id, auth)
    _ensure_proposal_owned(rt, order_id, proposal_id, order.user_id)
    try:
        return rt.watch_strategy.resolve_proposal(
            proposal_id, user_id=order.user_id, accept=False
        )
    except StrategyPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except StrategyError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/orders/{order_id}/purchase-advice")
def order_purchase_advice(
    order_id: int,
    request: Request,
    card_id: int | None = Query(default=None, ge=1),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 购买顾问：命中时刻的建议 + 依据 + 风险 + 历史备选对比（只读、需本人最终确认）。"""
    order = load_owned_order(rt, order_id, auth)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    if rt.ai_policy.cloud_allowed(order.user_id):
        enforce_ai_quota(rt, order.user_id, request)
    try:
        advice = rt.purchase_advisor.advice(order_id, card_id=card_id, user_id=order.user_id)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"advice": advice}


@router.get("/ai/watch/room", dependencies=[Depends(require_admin)])
def ai_watch_room(rt: Runtime = Depends(get_runtime)) -> dict:
    """管理端「AI 值守室」：全局值守回合日志、策略建议、可逆小代办与指标。"""
    logs = rt.ai_watch.list_logs(limit=60)["logs"]
    proposals = rt.watch_strategy.list_proposals(limit=40)["proposals"]
    auto_actions = []
    if rt.auto_actions is not None:
        auto_actions = rt.auto_actions.list_actions(limit=40)["actions"]
    return {
        "stats": rt.ai_watch.ops_stats(),
        "dominance": rt.ai_watch.dominance_stats(),
        "status": {
            "watch": rt.ai_watch.status(),
            "strategy": rt.watch_strategy.status(),
            "purchase_advisor": rt.purchase_advisor.status(),
            "auto_actions": rt.auto_actions.status() if rt.auto_actions is not None else None,
            "standup": rt.standup.status() if rt.standup is not None else None,
        },
        "logs": logs,
        "proposals": proposals,
        "auto_actions": auto_actions,
        "audit": rt.ai_audit.stats(),
    }
