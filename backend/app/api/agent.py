"""AI 智能体路由：能力目录 / 多轮运行 / 会话记忆 / 待确认方案（human-in-the-loop）。"""

from __future__ import annotations

import json
import queue
import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from app.api.deps import (
    AuthContext,
    enforce_ai_quota,
    enforce_rate_limit,
    get_auth,
    get_runtime,
)
from app.models import User
from app.runtime import Runtime
from app.services.agent_service import (
    AgentConflictError,
    AgentError,
    AgentNotFoundError,
)

router = APIRouter(prefix="/agent", tags=["agent"])


class AgentRunRequest(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    session_id: str | None = Field(default=None, max_length=64)
    workflow: str | None = Field(default=None, max_length=32)
    user_id: str | None = Field(default=None, max_length=64)


def _resolve_agent_user(
    rt: Runtime, auth: AuthContext, requested_user_id: str | None
) -> str:
    """普通用户只能操作自己的智能体会话；管理员需显式指定存在的 user_id。"""
    if auth.is_admin:
        uid = (requested_user_id or "").strip()
        if not uid:
            raise HTTPException(status_code=400, detail="管理员调用智能体接口需指定 user_id")
        with rt.session_factory() as session:
            if session.get(User, uid) is None:
                raise HTTPException(status_code=404, detail=f"用户不存在: {uid}")
        return uid
    if not auth.authenticated or not auth.user_id:
        raise HTTPException(
            status_code=401,
            detail="需要用户凭证（X-User-Id / X-User-Secret）或管理员口令",
        )
    if requested_user_id and requested_user_id != auth.user_id:
        raise HTTPException(status_code=403, detail="只能操作自己的智能体会话")
    return auth.user_id


def _raise_agent_error(exc: Exception) -> None:
    if isinstance(exc, AgentNotFoundError):
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if isinstance(exc, AgentConflictError):
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if isinstance(exc, AgentError):
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    raise exc


@router.get("/capabilities")
def agent_capabilities(rt: Runtime = Depends(get_runtime)) -> dict:
    """公开智能体能力目录（工作流、工具权限、运行模式与安全边界；不含任何密钥）。"""
    return rt.agent.capabilities()


@router.post("/run")
def agent_run(
    body: AgentRunRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """运行一轮智能体：云端工具调用优先，本地规划器兜底；修改类动作仅返回待确认方案。"""
    user_id = _resolve_agent_user(rt, auth, body.user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    if not auth.is_admin:
        enforce_ai_quota(rt, user_id, request)
    try:
        return rt.agent.run(
            user_id=user_id,
            text=body.text,
            session_id=body.session_id,
            workflow=body.workflow,
            channel="api",
        )
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        _raise_agent_error(exc)


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, default=str)}\n\n"


def _reply_chunks(text: str, size: int = 18) -> list[str]:
    """把答复切成小片段用于 SSE 渐进显示（按码点切片，保留中文完整）。"""
    chars = list(str(text or ""))
    if not chars:
        return []
    return ["".join(chars[idx : idx + size]) for idx in range(0, len(chars), size)]


@router.post("/run/stream")
def agent_run_stream(
    body: AgentRunRequest,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> StreamingResponse:
    """执行进度 SSE：运行中定时心跳，完成后推送 step / meta / delta（分段展示）与 done。

    注意：这不是 LLM token 级流式输出；delta 是完整答复生成后的分段渐进展示。
    """
    user_id = _resolve_agent_user(rt, auth, body.user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    if not auth.is_admin:
        enforce_ai_quota(rt, user_id, request)

    def generate():
        yield _sse("status", {"stage": "start", "message": "智能体正在规划并调用工具…"})
        events: queue.Queue = queue.Queue()
        streamed_parts: list[str] = []

        def _emit_delta(text: str) -> None:
            if not text:
                return
            streamed_parts.append(text)
            events.put(("delta", text))

        def _emit_reset() -> None:
            if streamed_parts:
                streamed_parts.clear()
                events.put(("delta_reset", None))

        def _worker() -> None:
            try:
                events.put(
                    (
                        "done",
                        rt.agent.run(
                            user_id=user_id,
                            text=body.text,
                            session_id=body.session_id,
                            workflow=body.workflow,
                            channel="api",
                            on_delta=_emit_delta,
                            on_delta_reset=_emit_reset,
                        ),
                    )
                )
            except Exception as exc:  # noqa: BLE001  # 在线程内交回生成器处理
                events.put(("err", exc))

        threading.Thread(target=_worker, name="ww-agent-sse", daemon=True).start()
        while True:
            try:
                kind, payload = events.get(timeout=2.0)
            except queue.Empty:
                yield _sse(
                    "status",
                    {"stage": "running", "message": "仍在执行工具调用/生成答复，请稍候…"},
                )
                continue
            if kind == "delta":
                # 真正的 LLM token 流式增量
                yield _sse("delta", {"text": payload})
                continue
            if kind == "delta_reset":
                yield _sse("delta_reset", {"reason": "intermediate_tool_call"})
                continue
            break
        if kind == "err":
            exc = payload
            status = 404 if isinstance(exc, AgentNotFoundError) else (
                409 if isinstance(exc, AgentConflictError) else (422 if isinstance(exc, AgentError) else 500)
            )
            yield _sse("error", {"status": status, "detail": str(exc)})
            return
        result = payload
        for step in result.get("steps") or []:
            if isinstance(step, dict) and step.get("type") == "tool":
                yield _sse("step", {"step": step})
        meta = {key: value for key, value in result.items() if key != "reply"}
        yield _sse("meta", meta)
        reply = str(result.get("reply") or "")
        streamed_text = "".join(streamed_parts).strip()
        if streamed_text and streamed_text == reply.strip():
            # 云端正流式增量已与最终答复一致：无需重复推送
            pass
        else:
            if streamed_parts:
                # 云端正流式内容因工具/降级被替换：先让前端清空临时文本
                yield _sse("delta_reset", {"reason": "final_sync"})
            for chunk in _reply_chunks(reply):
                yield _sse("delta", {"text": chunk})
        yield _sse("done", result)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/sessions")
def agent_sessions(
    user_id: str | None = None,
    limit: int = 20,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """列出当前用户的智能体会话（多轮记忆，可删除关闭）。"""
    target = _resolve_agent_user(rt, auth, user_id)
    return rt.agent.list_sessions(target, limit=limit)


@router.get("/sessions/{session_id}")
def agent_session_detail(
    session_id: str,
    user_id: str | None = None,
    limit: int = 30,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """查看单个会话的历史消息、工具步骤与待确认方案。"""
    target = _resolve_agent_user(rt, auth, user_id)
    try:
        return rt.agent.get_session(target, session_id, limit=limit)
    except Exception as exc:  # noqa: BLE001
        _raise_agent_error(exc)


@router.delete("/sessions/{session_id}")
def agent_session_close(
    session_id: str,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """关闭/归档一个智能体会话。"""
    target = _resolve_agent_user(rt, auth, user_id)
    try:
        return rt.agent.delete_session(target, session_id)
    except Exception as exc:  # noqa: BLE001
        _raise_agent_error(exc)


@router.post("/sessions/{session_id}/proposals/{proposal_id}/confirm")
def agent_confirm_proposal(
    session_id: str,
    proposal_id: str,
    request: Request,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """用户确认执行待确认方案（唯一允许产生修改的入口，显式人工确认）。"""
    target = _resolve_agent_user(rt, auth, user_id)
    enforce_rate_limit(request, rt, "llm", limit=rt.settings.llm_rate_limit_per_minute)
    try:
        return rt.agent.confirm_proposal(target, session_id, proposal_id)
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        _raise_agent_error(exc)


@router.post("/sessions/{session_id}/proposals/{proposal_id}/reject")
def agent_reject_proposal(
    session_id: str,
    proposal_id: str,
    user_id: str | None = None,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """忽略待确认方案（不产生任何修改）。"""
    target = _resolve_agent_user(rt, auth, user_id)
    try:
        return rt.agent.reject_proposal(target, session_id, proposal_id)
    except Exception as exc:  # noqa: BLE001
        _raise_agent_error(exc)


__all__ = ["router"]
