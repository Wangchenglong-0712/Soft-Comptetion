"""P1-7 跨应用入口：飞书机器人回调、绑定码、对话式委托与 PWA 分享配置。"""

from __future__ import annotations

import json

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.runtime import build_runtime
from app.services.channel_bot import FeishuClient


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _event(text: str, open_id: str = "ou_test_1", token: str | None = None) -> dict:
    payload = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "sender": {"sender_id": {"open_id": open_id}},
            "message": {
                "message_id": "om_test_1",
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        },
    }
    if token:
        payload["header"]["token"] = token
    return payload


def test_feishu_bind_and_conversational_order_flow(user_client):
    reg, headers = _register(user_client)
    # 未绑定提示
    unbound = user_client.post("/api/bots/feishu/events", json=_event("我的委托")).json()
    assert unbound["handled"] is True
    assert "绑定" in unbound["reply"]

    code_res = user_client.post("/api/me/channel-bindings/feishu/code", headers=headers)
    assert code_res.status_code == 200
    code = code_res.json()["binding_code"]["code"]
    assert len(code) == 6

    bound = user_client.post("/api/bots/feishu/events", json=_event(f"绑定 {code}")).json()
    assert "绑定成功" in bound["reply"]
    # 一次性：同一绑定码不能再次使用
    reuse = user_client.post("/api/bots/feishu/events", json=_event(f"绑定 {code}", open_id="ou_other")).json()
    assert "无效" in reuse["reply"]

    bindings = user_client.get("/api/me/channel-bindings", headers=headers).json()["bindings"]
    assert len(bindings) == 1
    assert bindings[0]["channel"] == "feishu"
    assert "***" in bindings[0]["external_id_masked"]

    # 对话式创建草稿 → 确认 → 取消
    created = user_client.post(
        "/api/bots/feishu/events",
        json=_event("帮我蹲明天福州飞成都的晚班机票，预算800，两张"),
    ).json()
    assert "已创建委托草稿 #" in created["reply"], created
    order_id = int(created["reply"].split("#")[1].split("：")[0])
    order = user_client.get(f"/api/orders/{order_id}", headers=headers).json()["order"]
    assert order["user_id"] == reg["user_id"]
    assert order["status"] == "draft"
    assert order["conditions"]["live_only"] == "true"

    confirmed = user_client.post("/api/bots/feishu/events", json=_event(f"确认 {order_id}")).json()
    assert "已开始盯守" in confirmed["reply"]
    assert user_client.get(f"/api/orders/{order_id}", headers=headers).json()["order"]["status"] == "watching"

    listed = user_client.post("/api/bots/feishu/events", json=_event("我的委托")).json()
    assert f"#{order_id}" in listed["reply"]

    cancelled = user_client.post("/api/bots/feishu/events", json=_event(f"取消 {order_id}")).json()
    assert "已取消" in cancelled["reply"]
    assert user_client.get(f"/api/orders/{order_id}", headers=headers).json()["order"]["status"] == "cancelled"

    # 帮助与无法识别
    assert "可用命令" in user_client.post("/api/bots/feishu/events", json=_event("帮助")).json()["reply"]
    assert "没听懂" in user_client.post("/api/bots/feishu/events", json=_event("讲个笑话")).json()["reply"]

    # 解绑
    assert user_client.delete(f"/api/me/channel-bindings/{bindings[0]['id']}", headers=headers).status_code == 200
    assert user_client.post("/api/bots/feishu/events", json=_event("我的委托")).json()["reply"].startswith("你的飞书还未绑定")


def test_feishu_verification_challenge_and_token(session_factory):
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        feishu_verification_token="secret-token",
    )
    runtime = build_runtime(session_factory, settings=settings)
    app = create_app(runtime=runtime)
    with TestClient(app, headers={"X-Admin-Token": settings.admin_token}) as client:
        challenge = client.post(
            "/api/bots/feishu/events",
            json={"type": "url_verification", "challenge": "abc123", "token": "secret-token"},
        )
        assert challenge.status_code == 200
        assert challenge.json() == {"challenge": "abc123"}
        denied = client.post("/api/bots/feishu/events", json=_event("帮助", token="wrong"))
        assert denied.status_code == 403
        unsupported = client.post(
            "/api/bots/feishu/events", json=_event("帮助", token="secret-token")
        )
        # 未绑定但 token 正确：返回引导文本
        assert "绑定" in unsupported.json()["reply"]


def test_feishu_client_reply_uses_tenant_token_and_reply_api():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path.endswith("/auth/v3/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-123", "expire": 7200})
        if "/im/v1/messages/" in request.url.path and request.url.path.endswith("/reply"):
            return httpx.Response(200, json={"code": 0, "msg": "ok"})
        return httpx.Response(404, json={"code": 404})

    settings = Settings(
        database_url="sqlite://",
        feishu_app_id="cli_test",
        feishu_app_secret="sec_test",
        feishu_api_base_url="http://testserver",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = FeishuClient(settings, http)
    assert client.configured is True
    result = client.reply_text("om_1", "你好")
    assert result["sent"] is True
    assert len(captured) == 2
    assert captured[1].headers["Authorization"] == "Bearer t-123"
    body = json.loads(captured[1].content)
    assert body["msg_type"] == "text"
    assert json.loads(body["content"])["text"] == "你好"
    # 第二次回复复用缓存的 token（不再请求鉴权接口）
    assert client.reply_text("om_2", "再来一条")["sent"] is True
    assert len(captured) == 3


def test_pwa_share_target_manifest_and_service_worker():
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "frontend" / "public"
    manifest = json.loads((root / "manifest.webmanifest").read_text(encoding="utf-8"))
    assert manifest["share_target"]["action"] == "/share-target"
    assert manifest["share_target"]["method"] == "POST"
    assert manifest["share_target"]["params"]["text"] == "text"
    assert any("image" in item for item in manifest["share_target"]["params"]["files"][0]["accept"])
    sw = (root / "sw.js").read_text(encoding="utf-8")
    assert "/share-target" in sw
    assert "ww-share-payload" in sw
