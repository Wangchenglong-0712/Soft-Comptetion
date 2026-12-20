"""WebSocket 端点：管理员端 / 用户端实时推送（按角色鉴权与消息过滤）。

- 管理员端：/ws?admin_token=<口令>  → 接收全部消息（事件流/拦截审计/所有卡片…）
- 用户端：  /ws?user_id=<id>        → 只接收属于自己的卡片/提醒/订单变更
- 两者都没有：拒绝连接（4401）
"""

from __future__ import annotations

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.api.deps import token_is_admin

router = APIRouter()


@router.websocket("/ws")
async def ws_endpoint(
    websocket: WebSocket,
    admin_token: str | None = Query(default=None),
    user_id: str | None = Query(default=None),
) -> None:
    runtime = websocket.app.state.runtime
    is_admin = token_is_admin(runtime, admin_token)
    uid = (user_id or "").strip()
    if not is_admin and not uid:
        await websocket.close(code=4401)
        return
    await runtime.ws_manager.connect(
        websocket, is_admin=is_admin, user_id=None if is_admin else uid
    )
    try:
        await websocket.send_json(
            {"type": "hello", "service": "wait4you", "role": "admin" if is_admin else "user"}
        )
        while True:
            # 客户端消息仅作保活/心跳，不处理内容
            await websocket.receive_text()
    except WebSocketDisconnect:
        runtime.ws_manager.disconnect(websocket)
    except Exception:  # noqa: BLE001  # 其余异常也一律清理连接
        runtime.ws_manager.disconnect(websocket)
