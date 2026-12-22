"""外部渠道入站回调路由（P1-7 跨应用）：飞书应用机器人事件。

安全：
- 配置 FEISHU_VERIFICATION_TOKEN 时校验 token；
- 配置 FEISHU_ENCRYPT_KEY 时校验 X-Lark-Signature 与时间戳窗口（防伪造/重放），
  并支持解密飞书加密事件（encrypt 字段，AES-256-CBC）；
- 事件按 event_id 去重（飞书重试不会重复建单）。
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import enforce_rate_limit, get_runtime
from app.runtime import Runtime
from app.services.channel_bot import ChannelBotService, FeishuClient

router = APIRouter(prefix="/bots", tags=["bots"])


@router.post("/feishu/events")
async def feishu_events(
    request: Request,
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """飞书事件订阅回调：url_verification / 消息事件 → 绑定与对话式委托。"""
    if rt.settings.env.lower() in ("prod", "production") and not (
        rt.settings.feishu_verification_token or rt.settings.feishu_encrypt_key
    ):
        raise HTTPException(
            status_code=403,
            detail="生产环境必须配置 FEISHU_VERIFICATION_TOKEN 或 FEISHU_ENCRYPT_KEY",
        )
    enforce_rate_limit(request, rt, "feishu_bot", limit=120)
    raw = await request.body()
    try:
        raw_text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise HTTPException(status_code=422, detail="请求体不是合法 UTF-8") from exc
    try:
        processed = rt.interaction_adapters.process_inbound(
            "feishu", dict(request.headers), raw_text
        )
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except (ValueError, LookupError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    if processed.get("duplicate"):
        return {
            "handled": True,
            "duplicate": True,
            "reply": "",
            "reply_sent": False,
            "reply_result": {"sent": False, "reason": "duplicate_event"},
        }
    payload = processed["payload"]

    try:
        return rt.channel_bot.handle_feishu_event(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
