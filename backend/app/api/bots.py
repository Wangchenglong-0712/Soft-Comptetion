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
from app.services.channel_bot import (
    decrypt_feishu_event,
    verify_feishu_signature,
    verify_feishu_timestamp,
)

logger = logging.getLogger(__name__)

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
        payload = json.loads(raw_text) if raw_text else None
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail="请求体不是合法 JSON") from exc
    if not isinstance(payload, dict):
        raise HTTPException(status_code=422, detail="请求体必须是 JSON 对象")

    encrypt_key = rt.settings.feishu_encrypt_key
    if encrypt_key:
        timestamp = request.headers.get("X-Lark-Request-Timestamp", "")
        nonce = request.headers.get("X-Lark-Request-Nonce", "")
        signature = request.headers.get("X-Lark-Signature", "")
        if not verify_feishu_timestamp(timestamp, rt.settings.feishu_event_max_age_seconds):
            raise HTTPException(status_code=403, detail="飞书事件时间戳无效或已过期")
        if not verify_feishu_signature(encrypt_key, timestamp, nonce, raw_text, signature):
            raise HTTPException(status_code=403, detail="飞书事件签名校验失败")
        if "encrypt" in payload:
            try:
                payload = decrypt_feishu_event(encrypt_key, str(payload.get("encrypt") or ""))
            except ValueError as exc:
                raise HTTPException(status_code=422, detail=str(exc)) from exc
    elif "encrypt" in payload:
        raise HTTPException(
            status_code=422,
            detail="收到飞书加密事件，请在 backend/.env 配置 FEISHU_ENCRYPT_KEY 后重启",
        )

    try:
        return rt.channel_bot.handle_feishu_event(payload)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
