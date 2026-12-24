"""服务端离线语音转文字路由：能力探测 + 短 WAV 上传识别（不持久化音频）。"""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Request
from starlette.concurrency import run_in_threadpool

from app.api.deps import (
    AuthContext,
    enforce_rate_limit,
    get_auth,
    get_runtime,
)
from app.runtime import Runtime
from app.services.local_speech import LocalSpeechError

router = APIRouter(prefix="/voice", tags=["voice"])

_LANG_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})?$")
_ALLOWED_CONTENT_TYPES = {
    "audio/wav",
    "audio/x-wav",
    "audio/wave",
    "audio/vnd.wave",
    "application/octet-stream",
}
_PRIVACY_NOTE = "服务端离线识别：音频仅在后端服务器临时处理并已即时删除，不上传云端、不落库"


@router.get("/status")
def voice_status(rt: Runtime = Depends(get_runtime)) -> dict:
    """公开语音能力状态（不含凭证/密钥；用户端据此决定是否启用服务端离线识别）。"""
    return {
        "local_asr": rt.local_speech.status(),
        "privacy": _PRIVACY_NOTE,
    }


@router.post("/transcribe")
async def voice_transcribe(
    request: Request,
    lang: str = "zh-CN",
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """上传短 WAV 并返回服务端离线识别文本；只回填草稿，不直接提交任何委托。"""
    if not auth.authenticated:
        raise HTTPException(status_code=401, detail="需要用户凭证（X-User-Id / X-User-Secret）")
    if not _LANG_RE.match(lang or ""):
        raise HTTPException(status_code=422, detail="不支持的语言参数")
    enforce_rate_limit(
        request, rt, "voice", limit=rt.settings.voice_rate_limit_per_minute
    )
    media_type = (request.headers.get("content-type") or "").split(";", 1)[0].strip().lower()
    if media_type not in _ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=415, detail="仅支持上传 WAV 音频（audio/wav）")
    max_bytes = int(rt.settings.voice_local_asr_max_bytes)
    content_length = (request.headers.get("content-length") or "").strip()
    if content_length.isdigit() and int(content_length) > max_bytes:
        raise HTTPException(status_code=413, detail="录音过大，请缩短语音后重试")
    wav_bytes = await request.body()
    if len(wav_bytes) > max_bytes:
        raise HTTPException(status_code=413, detail="录音过大，请缩短语音后重试")
    if not wav_bytes:
        raise HTTPException(status_code=422, detail="录音为空，请重新录音")
    try:
        result = await run_in_threadpool(rt.local_speech.transcribe, wav_bytes, lang)
    except LocalSpeechError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return {**result, "lang": lang, "privacy": _PRIVACY_NOTE}
