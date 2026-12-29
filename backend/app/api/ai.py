"""AI+ 路由：状态 / 一句话与多模态草稿 / AI 调用审计（管理端与用户端）。"""

from __future__ import annotations

import base64
import binascii

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import (
    AuthContext,
    enforce_ai_quota,
    enforce_rate_limit,
    get_auth,
    get_runtime,
    require_admin,
)
from app.runtime import Runtime

router = APIRouter(prefix="/ai", tags=["ai"])

_ALLOWED_IMAGE_TYPES = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}


class DraftRequest(BaseModel):
    text: str = Field(default="", max_length=500)
    image_base64: str | None = Field(default=None, max_length=6_000_000)
    image_media_type: str = Field(default="image/png", max_length=40)
    use_preferences: bool = True


@router.get("/status")
def ai_status(rt: Runtime = Depends(get_runtime)) -> dict:
    """公开 AI 能力状态（不泄露任何密钥）。"""
    assistant = rt.assistant.status()
    agent_caps = rt.agent.capabilities()
    return {
        **assistant,
        "forecast_enabled": bool(rt.settings.ai_forecast_enabled),
        "trip_plan_enabled": bool(rt.settings.ai_trip_plan_enabled),
        "shared_delegation_enabled": bool(rt.settings.ai_shared_delegation_enabled),
        "weather_available": bool(rt.settings.gaode_api_key),
        "payment_proof_ai": rt.payment_proof.status(),
        "daily_brief": rt.daily_brief.status(),
        "explain": rt.explain.status(),
        "share_mediator": rt.share_mediator.status(),
        "history_memory": rt.history_memory.status(),
        "watch": rt.ai_watch.status(),
        "watch_strategy": rt.watch_strategy.status(),
        "purchase_advisor": rt.purchase_advisor.status(),
        "auto_actions": rt.auto_actions.status() if rt.auto_actions is not None else None,
        "standup": rt.standup.status() if rt.standup is not None else None,
        "feishu_bot_configured": bool(rt.feishu_client.configured),
        "feishu_inbound_enabled": True,
        "agent": {
            "enabled": agent_caps["enabled"],
            "mode": agent_caps["mode"],
            "cloud_llm_available": agent_caps["cloud_llm_available"],
            "local_planner": agent_caps["local_planner"],
            "workflows": [item["id"] for item in agent_caps["workflows"]],
        },
        "features": [
            "ai_draft",
            "multimodal_intake",
            "price_forecast",
            "preference_memory",
            "trip_planning",
            "shared_delegation",
            "feishu_bot",
            "pwa_share_target",
            "local_fallback_model",
            "agent_orchestrator",
            "agent_tool_calling",
            "agent_human_confirmation",
            "payment_proof_ai_verify",
            "daily_brief",
            "payment_proof_ai",
            "decision_explain",
            "calibrated_forecast_probability",
            "share_ai_mediator",
            "local_history_memory",
            "ai_watch_rounds",
            "ai_watch_strategy_planner",
            "ai_purchase_advisor",
            "ai_standup",
            "ai_weekly_review",
            "ai_tiered_autonomy",
            "ai_reversible_actions",
            "ai_first_watch_decisions",
            "ai_dominance_metrics",
            "ai_standup_auto_refresh",
        ],
    }


@router.post("/draft")
def ai_draft(
    body: DraftRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """AI 帮填：一句话/截图 → 结构化草稿（只回填预览，不落库、不直接下单）。"""
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    text = body.text.strip()
    image_b64 = body.image_base64.strip() if body.image_base64 else None
    if not text and not image_b64:
        raise HTTPException(status_code=422, detail="请提供 text 或 image_base64")
    media_type = body.image_media_type.strip().lower()
    if image_b64:
        if media_type not in _ALLOWED_IMAGE_TYPES:
            raise HTTPException(status_code=422, detail="仅支持 PNG/JPEG/WEBP/GIF 图片")
        if image_b64.startswith("data:") and "," in image_b64:
            header, image_b64 = image_b64.split(",", 1)
            if "image/" in header:
                media_type = header.split(";", 1)[0].replace("data:", "").strip().lower()
        try:
            decoded = base64.b64decode(image_b64, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise HTTPException(status_code=422, detail="图片 base64 格式不正确") from exc
        if len(decoded) > rt.settings.ai_max_image_bytes:
            raise HTTPException(status_code=413, detail="图片过大，请压缩后再试")
    if auth.is_admin:
        user_id = None
    else:
        if not auth.authenticated or not auth.user_id:
            raise HTTPException(
                status_code=401,
                detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
            )
        user_id = auth.user_id
    enforce_ai_quota(rt, user_id, request)
    result = rt.assistant.draft(
        text=text,
        image_b64=image_b64,
        image_media_type=media_type,
        user_id=user_id,
        use_preferences=body.use_preferences,
    )
    return result


@router.get("/invocations", dependencies=[Depends(require_admin)])
def list_ai_invocations(
    limit: int = 50,
    user_id: str | None = None,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """管理端：查看全部 AI 调用审计记录（用途/模型/模式/护栏/采纳）。"""
    return rt.ai_audit.list_invocations(user_id=user_id, limit=limit)


@router.get("/stats", dependencies=[Depends(require_admin)])
def ai_stats(rt: Runtime = Depends(get_runtime)) -> dict:
    """管理端：AI 调用统计（云端/本地/降级分布与采纳率、延迟分位、按用途分解与近 7 日趋势）。"""
    return rt.ai_audit.stats()


@router.get("/ops", dependencies=[Depends(require_admin)])
def ai_ops(rt: Runtime = Depends(get_runtime)) -> dict:
    """管理端：AI 运营面板（调用审计统计 + 智能体运行/工具使用/护栏/待确认方案 + 配额）。"""
    return {
        "audit": rt.ai_audit.stats(),
        "agent": rt.agent.ops_stats(),
        "quota": {
            "daily_cloud_call_limit": int(rt.settings.ai_daily_cloud_call_limit),
            "daily_cloud_token_limit": int(
                getattr(rt.settings, "ai_daily_cloud_token_limit", 0) or 0
            ),
            "price_prompt_per_mtok": float(
                getattr(rt.settings, "ai_price_prompt_per_mtok", 0.0) or 0.0
            ),
            "price_completion_per_mtok": float(
                getattr(rt.settings, "ai_price_completion_per_mtok", 0.0) or 0.0
            ),
        },
        "features": {
            "payment_proof_ai": rt.payment_proof.status(),
            "daily_brief": rt.daily_brief.status(),
            "explain": rt.explain.status(),
            "share_mediator": rt.share_mediator.status(),
            "history_memory": rt.history_memory.status(),
            "watch": rt.ai_watch.status(),
            "watch_strategy": rt.watch_strategy.status(),
            "purchase_advisor": rt.purchase_advisor.status(),
            "auto_actions": rt.auto_actions.status() if rt.auto_actions is not None else None,
            "standup": rt.standup.status() if rt.standup is not None else None,
        },
        "watch": rt.ai_watch.ops_stats(),
        "dominance": rt.ai_watch.dominance_stats(),
    }


@router.get("/me/invocations")
def my_ai_invocations(
    limit: int = 30,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户端：查看与自己相关的 AI 调用记录（透明可控）。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    return {
        **rt.ai_audit.list_invocations(user_id=auth.user_id, limit=limit),
        "stats": rt.ai_audit.stats(user_id=auth.user_id),
    }


def _brief_target_user(auth: AuthContext, user_id: str | None) -> str:
    if auth.is_admin:
        target = (user_id or "").strip()
        if not target:
            raise HTTPException(status_code=400, detail="管理员查看守候简报需指定 user_id")
        return target
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    if user_id and user_id != auth.user_id:
        raise HTTPException(status_code=403, detail="只能查看自己的守候简报")
    return auth.user_id


@router.get("/daily-brief")
def get_daily_brief(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户端：读取最近一份 AI 主动守候简报（不存在时 brief 为 null）。"""
    target = _brief_target_user(auth, user_id)
    return {
        "brief": rt.daily_brief.latest_for_user(target),
        "schedule": rt.daily_brief.status(),
    }


@router.post("/daily-brief/generate")
def generate_daily_brief(
    request: Request,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户端：立即生成/刷新今日守候简报（只读生成，不推送、不改单）。"""
    target = _brief_target_user(auth, user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    enforce_ai_quota(rt, target, request)
    brief = rt.daily_brief.generate_for_user(target, force=True, persist=True, push=False)
    if brief is None:
        return {
            "brief": None,
            "message": "当前没有进行中的委托，暂时不需要守候简报",
        }
    rt.ws_notifier.notify_daily_brief(target, brief)
    return {"brief": brief, "message": "已生成今日守候简报"}


@router.get("/memory/search")
def search_my_history(
    q: str = "",
    limit: int = 5,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """本地长期记忆检索：只查本人历史委托/回执/决策卡/行程/会话，不调用云端。"""
    target = _brief_target_user(auth, user_id)
    return rt.history_memory.search(target, q, limit=limit)


@router.get("/memory/summary")
def my_history_summary(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """本地记忆文档统计（委托/回执/决策卡/行程/会话数量）。"""
    target = _brief_target_user(auth, user_id)
    return rt.history_memory.summary(target)
