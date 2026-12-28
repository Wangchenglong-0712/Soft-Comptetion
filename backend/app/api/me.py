"""用户数据主权路由：「我的数据」导出（JSON 审计包）与删除（需二次确认）。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field

from app.api.deps import AuthContext, enforce_rate_limit, get_auth, get_runtime
from app.runtime import Runtime
from app.services.preference_memory import PreferenceError
from app.services.wait_recap import build_wait_recap, build_weekly_review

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


@router.get("/wait-recap")
def wait_recap(
    user_id: str | None = None,
    limit: int = 50,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """等待成绩单：累计守候时长、巡检轮次、决策卡确认率与估算节省金额（只读，本地数据汇总）。"""
    target = _resolve_target_user(auth, user_id)
    basis = "final" if rt.settings.flight_fare_include_fees else "ticket"
    return build_wait_recap(rt.session_factory, target, price_basis=basis, limit=limit)


@router.get("/wait-recap/weekly")
def wait_recap_weekly(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """每周等待复盘：近 7 天活动/未命中主因/成绩单/AI 值守与策略统计/可采纳偏好观察。"""
    target = _resolve_target_user(auth, user_id)
    basis = "final" if rt.settings.flight_fare_include_fees else "ticket"
    observations: list[dict] = []
    try:
        observations = rt.preferences.list_observations(target)
    except Exception:  # noqa: BLE001  # 偏好观察失败不影响复盘主体
        observations = []
    return build_weekly_review(
        rt.session_factory,
        target,
        price_basis=basis,
        observations=observations,
    )


# ---------- Web Push 系统通知（VAPID）----------


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=16, max_length=512)
    auth: str = Field(min_length=8, max_length=128)


class PushSubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=10, max_length=1024)
    keys: PushKeys
    expirationTime: int | None = None


class PushUnsubscribeRequest(BaseModel):
    endpoint: str = Field(min_length=10, max_length=1024)


@router.get("/push/public-key")
def get_push_public_key(
    auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """返回 VAPID 公钥（供浏览器 pushManager.subscribe 使用）；未登录不返回。"""
    if not auth.authenticated:
        raise HTTPException(status_code=401, detail="需要有效凭证")
    return {"enabled": rt.web_push.enabled, "public_key": rt.web_push.public_key()}


@router.get("/push/status")
def get_push_status(
    auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    target = _resolve_target_user(auth, None)
    return {
        "enabled": rt.web_push.enabled,
        "public_key": rt.web_push.public_key(),
        "subscriptions": rt.web_push.list_for_user(target),
    }


@router.post("/push/subscribe")
def subscribe_push(
    body: PushSubscribeRequest,
    user_agent_header: str | None = Header(default=None, alias="User-Agent"),
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """登记浏览器 Web Push 订阅（需 HTTPS 安全上下文下由浏览器生成 endpoint/密钥）。"""
    if not rt.web_push.enabled:
        raise HTTPException(status_code=409, detail="Web Push 未启用（WEB_PUSH_ENABLED=false）")
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    try:
        result = rt.web_push.subscribe(
            auth.user_id,
            body.endpoint,
            body.keys.p256dh,
            body.keys.auth,
            user_agent=user_agent_header or "",
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"subscription": result}


@router.post("/push/unsubscribe")
def unsubscribe_push(
    body: PushUnsubscribeRequest,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    removed = rt.web_push.unsubscribe(auth.user_id, body.endpoint)
    return {"removed": removed}


# ---------- 通知通道自检（群机器人 / Web Push / 飞书 / Bark） ----------

NOTIFY_CHANNEL_LABELS = {
    "ws": "站内实时（页面打开时）",
    "web_push": "Web Push 系统通知",
    "webhook": "群机器人 Webhook",
    "wecom": "企业微信群机器人",
    "dingtalk": "钉钉群机器人",
    "bark": "Bark（iOS）",
    "feishu_app": "飞书应用消息",
}


def _notification_fallback(rt: Runtime, user_id: str) -> dict:
    """依据最近每通道投递结果判断回退/降级状态（只用聚合结果，不含密钥）。"""
    channel_names = list(rt.notify_channels)
    external = [name for name in channel_names if name != "ws"]
    latest = rt.notification_events.latest_by_channel(user_id)
    if not external:
        return {
            "state": "no_external",
            "degraded": True,
            "fallback_used": False,
            "failed_channels": [],
            "ok_channels": [],
            "advice": "未配置外部通知通道：页面关闭后无法送达，请配置 Web Push/企业微信/钉钉/Bark/Webhook。",
        }
    recorded = [(name, latest[name]) for name in external if name in latest]
    if not recorded:
        return {
            "state": "unverified",
            "degraded": False,
            "fallback_used": False,
            "failed_channels": [],
            "ok_channels": [],
            "advice": "已配置外部通知通道但暂无投递记录，可点「发送测试通知」验证真实到达。",
        }
    ok_channels = [name for name, event in recorded if event.get("ok")]
    failed_channels = [name for name, event in recorded if not event.get("ok")]
    if ok_channels and failed_channels:
        return {
            "state": "partial_fallback",
            "degraded": False,
            "fallback_used": True,
            "failed_channels": failed_channels,
            "ok_channels": ok_channels,
            "advice": (
                f"最近投递部分通道失败（{'、'.join(failed_channels)}），"
                f"已由其他通道接管（{'、'.join(ok_channels)}）。"
            ),
        }
    if failed_channels and not ok_channels:
        return {
            "state": "all_failed",
            "degraded": True,
            "fallback_used": True,
            "failed_channels": failed_channels,
            "ok_channels": [],
            "advice": "最近一次外部通道全部失败，已回退站内实时提醒（仅页面打开时可见）；请检查各通道配置。",
        }
    return {
        "state": "ok",
        "degraded": False,
        "fallback_used": False,
        "failed_channels": [],
        "ok_channels": ok_channels,
        "advice": "外部通知通道最近投递正常。",
    }


@router.get("/notifications/status")
def notification_channels_status(
    auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """列出当前启用通道、当前身份订阅情况、最近每通道投递结果与回退/降级建议。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    latest = rt.notification_events.latest_by_channel(auth.user_id)
    channels: list[dict] = []
    for name in rt.notify_channels:
        item: dict = {
            "channel": name,
            "label": NOTIFY_CHANNEL_LABELS.get(name, name),
            "testable": name != "ws" and hasattr(rt.notify_channels[name], "send_test"),
            "last_event": latest.get(name),
        }
        if name == "web_push":
            item["subscriptions"] = len(rt.web_push.list_for_user(auth.user_id))
        channels.append(item)
    return {
        "channels": channels,
        "external_count": sum(1 for item in channels if item["channel"] != "ws"),
        "rate_limit_per_minute": 6,
        "fallback": _notification_fallback(rt, auth.user_id),
    }


@router.post("/notifications/test")
def test_notification_channels(
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """向当前身份逐个外部通道发送测试消息，返回每通道真实结果并记录最近投递状态。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    enforce_rate_limit(request, rt, "notify_test", limit=6)
    results: list[dict] = []
    for name, channel in rt.notify_channels.items():
        if name == "ws":
            continue
        sender = getattr(channel, "send_test", None)
        if sender is None:
            continue
        try:
            if name in ("web_push", "feishu_app"):
                ok, error = sender(auth.user_id)
            else:
                ok, error = sender()
        except Exception as exc:  # noqa: BLE001  # 单通道异常不影响其他通道结果
            ok, error = False, str(exc)[:200]
        error_text = None if ok else (error or "发送失败")
        results.append(
            {
                "channel": name,
                "label": NOTIFY_CHANNEL_LABELS.get(name, name),
                "ok": bool(ok),
                "error": error_text,
            }
        )
        rt.notification_events.record(
            user_id=auth.user_id,
            channel=name,
            kind="channel_test",
            ok=bool(ok),
            error=error_text,
        )
    hint = None
    if not results:
        hint = (
            "当前未配置外部通知通道：手机页面关闭时无法送达。"
            "可在 backend/.env 配置 NOTIFY_WEBHOOK_URL / NOTIFY_WECOM_WEBHOOK_URL / "
            "NOTIFY_DINGTALK_WEBHOOK_URL / NOTIFY_BARK_URL 或开启 Web Push。"
        )
    return {
        "results": results,
        "channel_count": len(results),
        "any_ok": any(item["ok"] for item in results),
        "hint": hint,
        "fallback": _notification_fallback(rt, auth.user_id),
    }


class CalendarSubscriptionRequest(BaseModel):
    label: str = Field(default="我的望航行程", min_length=1, max_length=64)


@router.get("/calendar/subscription")
def calendar_subscription_status(
    auth: AuthContext = Depends(get_auth), rt: Runtime = Depends(get_runtime)
) -> dict:
    """查询系统日历只读订阅状态（不返回令牌原文/摘要）。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    return {"subscription": rt.calendar_subscriptions.status(auth.user_id)}


@router.post("/calendar/subscription")
def create_calendar_subscription(
    request: Request,
    body: CalendarSubscriptionRequest | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """生成（或轮换）只读 webcal 订阅链接；令牌原文只在本次响应返回。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    enforce_rate_limit(request, rt, "calendar_subscription", limit=10)
    label = body.label if body is not None else "我的望航行程"
    return {"subscription": rt.calendar_subscriptions.create(auth.user_id, label=label)}


@router.delete("/calendar/subscription")
def revoke_calendar_subscription(
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """撤销系统日历订阅链接（旧链接立即失效）。"""
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    enforce_rate_limit(request, rt, "calendar_subscription", limit=10)
    return {"revoked": rt.calendar_subscriptions.revoke(auth.user_id)}


@router.post("/recovery-code/rotate")
def rotate_recovery_code(
    request: Request,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """重新生成身份恢复码：旧恢复码与已迁移设备令牌立即失效（防恢复码泄露）。"""
    target = _resolve_target_user(auth, user_id)
    enforce_rate_limit(request, rt, "recovery_rotate", limit=10)
    try:
        new_secret = rt.user_service.rotate_secret(target, revoke_device_tokens=True)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {
        "user_id": target,
        "user_secret": new_secret,
        "device_tokens_revoked": True,
        "note": "旧恢复码与已迁移设备令牌已失效，请立即保存新的恢复码",
    }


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


# ---------- 长期偏好记忆（P1-6）：显式查看 / 编辑 / 清空 / 重新学习 ----------


class PreferenceUpdateRequest(BaseModel):
    entries: dict = Field(default_factory=dict)


class AIPolicyUpdateRequest(BaseModel):
    cloud_ai_enabled: bool


@router.get("/ai-policy")
def get_ai_policy(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户级 AI 数据边界：是否允许把文本/截图/工具摘要发送到云端大模型。"""
    target = _resolve_target_user(auth, user_id)
    return {"ai_policy": rt.ai_policy.get(target)}


@router.put("/ai-policy")
def update_ai_policy(
    body: AIPolicyUpdateRequest,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """开启仅本地 AI 后：AI 帮填/行程规划/智能体/核价均跳过云端调用，强制本地模型/规则。"""
    target = _resolve_target_user(auth, user_id)
    return {
        "ai_policy": rt.ai_policy.set(target, cloud_ai_enabled=body.cloud_ai_enabled)
    }


@router.get("/preferences")
def get_preferences(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    target = _resolve_target_user(auth, user_id)
    return {"preferences": rt.preferences.get_profile(target)}


@router.put("/preferences")
def update_preferences(
    body: PreferenceUpdateRequest,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    target = _resolve_target_user(auth, user_id)
    try:
        profile = rt.preferences.update_manual(target, body.entries)
    except PreferenceError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"preferences": profile}


@router.delete("/preferences")
def clear_preferences(
    user_id: str | None = None,
    pause_learning: bool = True,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    target = _resolve_target_user(auth, user_id)
    profile = rt.preferences.clear(target, pause_learning=pause_learning)
    return {"preferences": profile}


@router.post("/preferences/refresh")
def refresh_preferences(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    target = _resolve_target_user(auth, user_id)
    return {"preferences": rt.preferences.refresh(target)}


@router.get("/preferences/observations")
def list_preference_observations(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """可见的偏好观察（从明确改单行为提炼；待采纳/已采纳/已忽略）。"""
    target = _resolve_target_user(auth, user_id)
    return {"observations": rt.preferences.list_observations(target)}


@router.post("/preferences/observations/{observation_id}/accept")
def accept_preference_observation(
    observation_id: str,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """采纳一条偏好观察：写入手工偏好（后续自动学习不覆盖）。"""
    target = _resolve_target_user(auth, user_id)
    try:
        profile = rt.preferences.accept_observation(target, observation_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PreferenceError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return {"preferences": profile}


@router.post("/preferences/observations/{observation_id}/dismiss")
def dismiss_preference_observation(
    observation_id: str,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """忽略一条偏好观察（不修改偏好；记为 dismissed 防止重复打扰）。"""
    target = _resolve_target_user(auth, user_id)
    try:
        profile = rt.preferences.dismiss_observation(target, observation_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return {"preferences": profile}


@router.get("/preferences/defaults")
def preference_defaults(
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    target = _resolve_target_user(auth, user_id)
    return rt.preferences.suggest_defaults(target)


# ---------- 跨应用绑定（P1-7 飞书机器人） ----------


@router.post("/channel-bindings/{channel}/code")
def create_channel_bind_code(
    channel: str,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    if channel != "feishu":
        raise HTTPException(status_code=404, detail="仅支持 feishu 渠道")
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    return {"binding_code": rt.channel_bot.create_bind_code(auth.user_id, channel=channel)}


@router.get("/channel-bindings")
def list_channel_bindings(
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    return rt.channel_bot.list_bindings(auth.user_id)


@router.delete("/channel-bindings/{binding_id}")
def delete_channel_binding(
    binding_id: int,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(status_code=401, detail="需要用户凭证")
    try:
        return rt.channel_bot.delete_binding(auth.user_id, binding_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
