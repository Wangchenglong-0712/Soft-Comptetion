"""WebSocket 端点：PC 看板 / 手机 H5 实时收推送。"""

from __future__ import annotations

from fastapi import APIRouter, WebSocket, WebSocketDisconnect

router = APIRouter()


@router.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    runtime = websocket.app.state.runtime
    await runtime.ws_manager.connect(websocket)
    try:
        await websocket.send_json({"type": "hello", "service": "wait4you"})
        while True:
            # 客户端消息仅作保活/心跳，不处理内容
            await websocket.receive_text()
    except WebSocketDisconnect:
        runtime.ws_manager.disconnect(websocket)
    except Exception:  # noqa: BLE001  # 其余异常也一律清理连接
        runtime.ws_manager.disconnect(websocket)
