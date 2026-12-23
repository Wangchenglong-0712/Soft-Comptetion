"""两端分离（管理员端 / 用户端）与架构性能测试。"""

import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.main import create_app
from app.services.ws_notifier import ConnectionManager


# ---------- 权限边界 ----------


def test_admin_endpoints_require_token(runtime):
    """不带口令：管理端接口一律 401；用户端带 user_id 的查询不需要口令。"""
    with TestClient(create_app(runtime=runtime)) as anon:
        assert anon.get("/api/orders").status_code == 401
        assert anon.get("/api/cards").status_code == 401
        assert anon.get("/api/receipts").status_code == 401
        assert anon.post("/api/demo/reset").status_code == 401
        assert anon.post("/api/flight/poll").status_code == 401
        assert anon.post("/api/demo/seed").status_code == 401
        assert anon.get("/api/flight/polls").status_code == 401
        # 错误口令仍然 401
        assert anon.get("/api/orders", headers={"X-Admin-Token": "wrong"}).status_code == 401

        # 仅自报 user_id 不再放行：必须携带有效的用户凭证
        assert anon.get("/api/orders?user_id=u_demo").status_code == 401
        assert anon.get("/api/cards?user_id=u_demo").status_code == 401
        assert anon.get("/api/receipts?user_id=u_demo").status_code == 401

        # 匿名注册后凭 (X-User-Id, X-User-Secret) 即可看自己的数据，不需要口令
        reg = anon.post("/api/users/register").json()
        creds = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
        assert anon.get(f"/api/orders?user_id={reg['user_id']}", headers=creds).status_code == 200
        assert anon.get(f"/api/cards?user_id={reg['user_id']}", headers=creds).status_code == 200
        assert anon.get(f"/api/receipts?user_id={reg['user_id']}", headers=creds).status_code == 200
        # 看别人的数据 → 403
        assert anon.get("/api/orders?user_id=u_demo", headers=creds).status_code == 403
        # 口令错误 → 401
        bad = {"X-User-Id": reg["user_id"], "X-User-Secret": "wrong"}
        assert anon.get(f"/api/orders?user_id={reg['user_id']}", headers=bad).status_code == 401


def test_user_scoped_lists_only_own_data(client):
    """用户端列表只看自己的委托，管理员端看全部。"""
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 900,
    }
    for uid in ("u_a", "u_b"):
        assert client.post("/api/orders", json={**base, "user_id": uid}).status_code == 200

    a = client.get("/api/orders?user_id=u_a").json()["orders"]
    b = client.get("/api/orders?user_id=u_b").json()["orders"]
    all_orders = client.get("/api/orders").json()["orders"]

    assert {o["user_id"] for o in a} == {"u_a"} and len(a) == 1
    assert {o["user_id"] for o in b} == {"u_b"} and len(b) == 1
    assert len(all_orders) == 2


def test_ws_rejects_anonymous_connection(runtime):
    """不发送鉴权首帧 / 凭据错误：服务端以 4401 关闭，收不到任何业务消息。"""
    with TestClient(create_app(runtime=runtime)) as anon:
        with anon.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "user_id": "u_demo", "user_secret": "wrong"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 4401
        # 首帧不是 auth：同样 4401
        with anon.websocket_connect("/ws") as ws:
            ws.send_json({"type": "hello"})
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
            assert exc.value.code == 4401


def test_ws_user_role_hello(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        reg = anon.post("/api/users/register").json()
        with anon.websocket_connect("/ws") as ws:
            ws.send_json(
                {
                    "type": "auth",
                    "user_id": reg["user_id"],
                    "user_secret": reg["user_secret"],
                }
            )
            hello = ws.receive_json()
            assert hello["type"] == "hello"
            assert hello["role"] == "user"


class FakeWS:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def accept(self) -> None:
        return None

    async def send_json(self, message: dict) -> None:
        self.sent.append(message)


def test_connection_manager_routes_messages_by_role():
    """管理员收全量；用户只收自己的卡片/提醒；事件流和拦截只发管理员。"""

    async def scenario() -> None:
        mgr = ConnectionManager()
        admin, user_a, user_b = FakeWS(), FakeWS(), FakeWS()
        await mgr.connect(admin, is_admin=True)
        await mgr.connect(user_a, user_id="u_a")
        await mgr.connect(user_b, user_id="u_b")

        # 属于 u_a 的卡片消息：管理员 + u_a 收到，u_b 收不到
        await mgr.broadcast({"type": "card"}, user_id="u_a")
        assert len(admin.sent) == 1
        assert len(user_a.sent) == 1
        assert user_b.sent == []

        # 事件流 / 拦截审计：只发管理员
        await mgr.broadcast({"type": "event"}, admin_only=True)
        assert len(admin.sent) == 2
        assert len(user_a.sent) == 1
        assert user_b.sent == []

        # hello 之类的公共消息：全体
        await mgr.broadcast({"type": "hello"})
        assert [len(c.sent) for c in (admin, user_a, user_b)] == [3, 2, 1]

        assert mgr.roles() == {"admin": 1, "user": 2}

    asyncio.run(scenario())
