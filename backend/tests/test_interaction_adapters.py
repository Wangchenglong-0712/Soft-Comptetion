"""P-04 交互适配器契约与飞书交互卡片按钮测试。"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import pytest
from sqlalchemy import select

from app.config import Settings
from app.models import DecisionCard, DelegationOrder
from app.services.interaction_adapters import (
    AdapterRegistry,
    FeishuBotAdapter,
    GenericWebhookAdapter,
    InteractionAdapter,
    WebhookAdapter,
)
from app.services.clock import now_utc


def _generic_settings(**overrides) -> Settings:
    base = dict(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        generic_adapter_enabled=True,
        generic_adapter_secret="generic-secret",
    )
    base.update(overrides)
    return Settings(**base)


def _signed_headers(secret: str, raw_body: str, *, ts: float | None = None) -> dict:
    timestamp = str(int(time.time() if ts is None else ts))
    signature = hmac.new(
        secret.encode("utf-8"), f"{timestamp}.{raw_body}".encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return {"X-WW-Timestamp": timestamp, "X-WW-Signature": signature}


def test_adapter_registry_metadata_enable_and_generic_sign_replay(session_factory):
    settings = _generic_settings()
    registry = AdapterRegistry(
        [
            WebhookAdapter(settings),
            FeishuBotAdapter(settings),
            GenericWebhookAdapter(settings),
        ]
    )
    items = {item["name"]: item for item in registry.list_metadata()}
    assert set(items) == {"webhook", "feishu", "generic"}
    assert items["webhook"]["direction"] == "outbound"
    assert items["feishu"]["direction"] == "both"
    assert items["generic"]["enabled"] is True
    assert "signature" in items["generic"]["capabilities"]

    body = json.dumps(
        {"event_id": "evt-generic-1", "external_user_id": "ext-1", "text": "我的委托"},
        ensure_ascii=False,
    )
    headers = _signed_headers("generic-secret", body)
    first = registry.process_inbound("generic", headers, body)
    assert first["duplicate"] is False
    inbound = first["inbound"]
    assert inbound.adapter == "generic" and inbound.kind == "text"
    assert inbound.external_user_id == "ext-1" and inbound.text == "我的委托"
    assert inbound.event_id == "evt-generic-1"

    # 同一 event_id 重放：被幂等去重拦截
    replay = registry.process_inbound("generic", headers, body)
    assert replay["duplicate"] is True and replay["inbound"] is None

    # 篡改签名 / 过期时间戳均拒绝
    tampered = {**headers, "X-WW-Signature": "0" * 64}
    with pytest.raises(PermissionError):
        registry.process_inbound("generic", tampered, body)
    stale = _signed_headers("generic-secret", body, ts=time.time() - 3600)
    with pytest.raises(PermissionError):
        registry.process_inbound("generic", stale, body)

    # 启停与身份绑定/解析
    assert registry.set_enabled("generic", False) is True
    with pytest.raises(PermissionError):
        registry.process_inbound("generic", headers, body)
    adapter = registry.get("generic")
    adapter.bind_identity(session_factory, "u_bound", "ext-bound")
    assert adapter.resolve_identity(session_factory, "ext-bound") == "u_bound"
    assert adapter.deep_link(12) == "/u?order=12"
    assert registry.unregister("generic") is True


def test_feishu_adapter_parses_normalized_inbound_and_formats() -> None:
    settings = Settings(database_url="sqlite://", feishu_verification_token="tok")
    adapter = FeishuBotAdapter(settings)
    message_payload = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "event_id": "evt-msg-1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_1"}},
            "message": {
                "message_id": "om_1",
                "message_type": "text",
                "content": json.dumps({"text": "我的委托"}),
            },
        },
    }
    inbound = adapter.parse_inbound(message_payload)
    assert inbound.kind == "text"
    assert inbound.external_user_id == "ou_1" and inbound.text == "我的委托"
    assert inbound.event_id == "evt-msg-1"

    action_payload = {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "event_id": "evt-act-1"},
        "event": {
            "operator": {"open_id": "ou_1"},
            "action": {"value": {"action": "card_confirm", "card_id": 3, "order_id": 7}},
        },
    }
    action = adapter.parse_inbound(action_payload)
    assert action.kind == "card_action"
    assert action.external_user_id == "ou_1"
    assert action.action["action"] == "card_confirm" and action.action["card_id"] == 3

    verify = adapter.parse_inbound({"type": "url_verification", "challenge": "x"})
    assert verify.kind == "verification"
    assert adapter.format_outbound("text", {"text": "hi"}) == {
        "msg_type": "text",
        "content": {"text": "hi"},
    }
    assert adapter.deep_link(5) == "/u?order=5"


def test_webhook_adapter_formats_group_robots() -> None:
    generic = WebhookAdapter(Settings(database_url="sqlite://", notify_webhook_url="https://qyapi.weixin.qq.com/hook/x"))
    out = generic.format_outbound("text", {"content": "hello", "wingwatch": {"order_id": 1}})
    assert out["msgtype"] == "text" and out["text"]["content"] == "hello"
    feishu = WebhookAdapter(
        Settings(
            database_url="sqlite://",
            notify_webhook_url="https://open.feishu.cn/open-apis/bot/v2/hook/x",
        )
    )
    assert feishu.format_outbound("text", {"content": "hello"}) == {
        "msg_type": "text",
        "content": {"text": "hello"},
    }


def test_custom_adapter_can_be_registered_without_core_changes() -> None:
    class EchoAdapter(InteractionAdapter):
        name = "echo"
        direction = "inbound"
        capabilities = ("inbound_text",)

        def parse_inbound(self, payload):
            from app.services.interaction_adapters import NormalizedInbound

            return NormalizedInbound(
                adapter=self.name, kind="text", text=str(payload.get("text") or "")
            )

    registry = AdapterRegistry([EchoAdapter(Settings(database_url="sqlite://"))])
    result = registry.process_inbound("echo", {}, json.dumps({"text": "ping"}))
    assert result["inbound"].text == "ping"
    assert registry.get("echo").deep_link() == "/u"


def test_adapters_api_lists_registered_adapters(client):
    resp = client.get("/api/adapters")
    assert resp.status_code == 200
    names = {item["name"] for item in resp.json()["adapters"]}
    assert {"webhook", "feishu", "generic"} <= names


def test_feishu_card_action_buttons_confirm_reject_and_idempotent(user_client, runtime):
    reg = user_client.post("/api/users/register").json()
    uid = reg["user_id"]
    headers = {"X-User-Id": uid, "X-User-Secret": reg["user_secret"]}
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    order = user_client.post(
        "/api/orders",
        headers=admin,
        json={
            "user_id": uid,
            "target": "MU5108 福州-成都",
            "category": "flight",
            "conditions": {
                "flight_no": "MU5108",
                "route": "福州-成都",
                "date": "2027-02-14",
                "time_pref": "晚",
            },
            "quantity": 2,
            "budget_max": 800,
            "valid_until": "2027-02-13T00:00:00Z",
        },
    ).json()["order"]
    assert user_client.post(f"/api/orders/{order['id']}/activate", headers=admin).status_code == 200

    # 绑定飞书 open_id
    from app.models import ChannelBinding

    with runtime.session_factory.begin() as session:
        session.add(ChannelBinding(channel="feishu", external_id="ou_cards", user_id=uid))

    assert user_client.post("/api/demo/inject/flight_price_drop", headers=admin).status_code == 200
    cards = user_client.get(f"/api/cards?user_id={uid}", headers=headers).json()["cards"]
    assert len(cards) == 1
    card_id = cards[0]["id"]

    def action_event(event_id: str, action: str, open_id: str = "ou_cards") -> dict:
        return {
            "schema": "2.0",
            "header": {"event_type": "card.action.trigger", "event_id": event_id},
            "event": {
                "operator": {"open_id": open_id},
                "action": {
                    "value": {"action": action, "card_id": card_id, "order_id": order["id"]}
                },
            },
        }

    # 先点「不要了」→ 卡片拒绝、订单回蹲守
    rejected = user_client.post(
        "/api/bots/feishu/events", json=action_event("evt-card-reject", "card_reject")
    )
    assert rejected.status_code == 200, rejected.text
    assert rejected.json()["card_action"]["ok"] is True
    assert rejected.json()["toast"]["type"] == "success"
    with runtime.session_factory() as session:
        assert session.get(DecisionCard, card_id).status.value == "rejected"
        assert session.get(DelegationOrder, order["id"]).status.value == "watching"

    # 同一 event_id 重放不重复执行
    dup = user_client.post(
        "/api/bots/feishu/events", json=action_event("evt-card-reject", "card_reject")
    )
    assert dup.json()["duplicate"] is True

    # 再注入一次生成新卡 → 点「同意购买」→ 成交
    assert user_client.post("/api/demo/inject/flight_price_drop", headers=admin).status_code == 200
    cards2 = user_client.get(f"/api/cards?user_id={uid}", headers=headers).json()["cards"]
    new_card = next(c for c in cards2 if c["status"] == "pending")
    confirm_payload = {
        "schema": "2.0",
        "header": {"event_type": "card.action.trigger", "event_id": "evt-card-confirm"},
        "event": {
            "operator": {"open_id": "ou_cards"},
            "action": {
                "value": {
                    "action": "card_confirm",
                    "card_id": new_card["id"],
                    "order_id": order["id"],
                }
            },
        },
    }
    confirmed = user_client.post("/api/bots/feishu/events", json=confirm_payload)
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["card_action"]["ok"] is True
    with runtime.session_factory() as session:
        assert session.get(DelegationOrder, order["id"]).status.value == "executed"

    # 未绑定用户点击 → 提示绑定，不执行
    unbound = user_client.post(
        "/api/bots/feishu/events", json=action_event("evt-card-unbound", "card_confirm", "ou_x")
    )
    assert unbound.json()["card_action"]["ok"] is False
    assert "绑定" in unbound.json()["toast"]["content"]
