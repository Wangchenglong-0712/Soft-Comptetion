"""WebSocket 端点：首帧鉴权 + 按角色路由消息（口令不出现在 URL / 访问日志里）。

连接建立后，客户端须在 5 秒内发送首帧 JSON：
- 管理员端：{"type": "auth", "admin_token": "<口令>"}  → 接收全部消息；
- 用户端：  {"type": "auth", "user_id": "<id>", "user_secret": "<用户口令>"} → 只接收自己的消息；
鉴权失败或超时：服务端以 4401 关闭连接。
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.api.deps import register_auth_failure, token_is_admin
from app.services.client_ip import request_is_https

logger = logging.getLogger(__name__)

router = APIRouter()

_AUTH_TIMEOUT_SECONDS = 5.0


async def _close(websocket: WebSocket, code: int) -> None:
    try:
        await websocket.close(code=code)
    except Exception:  # noqa: BLE001  # 客户端可能已断开
        pass


@router.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    runtime = websocket.app.state.runtime
    if bool(getattr(runtime.settings, "require_https", False)):
        peer = websocket.client.host if websocket.client else "unknown"
        if not request_is_https(
            websocket.url.scheme,
            peer,
            websocket.headers.get("x-forwarded-proto"),
            runtime.settings.trusted_proxies,
        ):
            await websocket.close(code=4403)
            return
    await websocket.accept()

    # 1) 首帧鉴权：管理员口令 或 用户 ID + 用户口令
    try:
        frame = await asyncio.wait_for(
            websocket.receive_json(), timeout=_AUTH_TIMEOUT_SECONDS
        )
    except (asyncio.TimeoutError, WebSocketDisconnect, ValueError):
        await _close(websocket, 4401)
        return
    except Exception:  # noqa: BLE001  # 非 JSON / 协议异常一律拒绝
        await _close(websocket, 4401)
        return

    if not isinstance(frame, dict) or frame.get("type") != "auth":
        await _close(websocket, 4401)
        return

    admin_token = str(frame.get("admin_token") or "") or None
    is_admin = token_is_admin(runtime, admin_token, str(frame.get("admin_totp") or "") or None)
    uid = str(frame.get("user_id") or "").strip()
    if is_admin:
        await runtime.ws_manager.connect(websocket, is_admin=True, user_id=None, accepted=True)
    elif uid and runtime.user_service.verify(uid, str(frame.get("user_secret") or "")):
        await runtime.ws_manager.connect(websocket, is_admin=False, user_id=uid, accepted=True)
    else:
        allowed = register_auth_failure(
            runtime,
            peer=websocket.client.host if websocket.client else "unknown",
            forwarded_for=websocket.headers.get("x-forwarded-for"),
            admin=bool(admin_token),
        )
        await _close(websocket, 4401 if allowed else 4429)
        return

    try:
        await websocket.send_json(
            {"type": "hello", "service": "wingwatch", "role": "admin" if is_admin else "user"}
        )
        while True:
            # 客户端消息仅作保活/心跳，不处理内容
            await websocket.receive_text()
    except WebSocketDisconnect:
        runtime.ws_manager.disconnect(websocket)
    except Exception:  # noqa: BLE001  # 其余异常也一律清理连接
        runtime.ws_manager.disconnect(websocket)
