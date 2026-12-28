"""委托单 API 测试：解析 / 创建 / 一人一单 / 生效 / 终止 / 回执。"""

import pytest


def _spec_payload(client, text: str) -> dict:
    resp = client.post("/api/orders/parse", json={"text": text})
    assert resp.status_code == 200
    spec = resp.json()["spec"]
    spec["user_id"] = "u_demo"
    return spec


def test_parse_returns_rules_spec_without_llm(client):
    spec = client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"},
    ).json()["spec"]

    assert spec["parse_mode"] == "rules"  # 测试运行时无 LLM
    assert spec["target"] == "梵高光影艺术展"
    assert spec["quantity"] == 2
    assert spec["budget_max"] == 200
    assert spec["category"] == "ticket"
    assert spec["follow_up_questions"] == []


def test_parse_missing_budget_returns_follow_up(client):
    spec = client.post(
        "/api/orders/parse", json={"text": "帮我蹲周六的梵高光影艺术展退票，两张"}
    ).json()["spec"]
    assert any("预算" in q for q in spec["follow_up_questions"])


def test_create_activate_list_cancel_flow(client):
    spec = _spec_payload(client, "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    created = client.post("/api/orders", json=spec)
    assert created.status_code == 200
    order = created.json()["order"]
    assert order["status"] == "draft"
    assert order["valid_until_local"]  # 后端已换算本地时间

    # 生效
    activated = client.post(f"/api/orders/{order['id']}/activate").json()["order"]
    assert activated["status"] == "watching"

    # 列表
    orders = client.get("/api/orders").json()["orders"]
    assert orders[0]["id"] == order["id"]
    assert orders[0]["status"] == "watching"

    # 回执时间线
    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    assert [r["action"] for r in receipts] == ["created", "activated"]

    # 终止
    cancelled = client.post(f"/api/orders/{order['id']}/cancel").json()["order"]
    assert cancelled["status"] == "cancelled"


def test_duplicate_active_order_returns_409(client):
    spec = _spec_payload(client, "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    first = client.post("/api/orders", json=spec)
    assert first.status_code == 200

    second = client.post("/api/orders", json=spec)
    assert second.status_code == 409
    assert "一人一单" in second.json()["detail"]

    # 不同用户不受限
    spec_bob = dict(spec)
    spec_bob["user_id"] = "u_bob"
    assert client.post("/api/orders", json=spec_bob).status_code == 200


def test_missing_order_returns_404(client):
    assert client.post("/api/orders/999/activate").status_code == 404
    assert client.get("/api/orders/999").status_code == 404
    assert client.get("/api/orders/999/receipts").status_code == 404
    assert client.post("/api/orders/999/cancel").status_code == 404


def test_unknown_inject_scenario_returns_404(client):
    assert client.post("/api/demo/inject/nonexistent").status_code == 404


def test_flight_polls_endpoint_empty(client):
    resp = client.get("/api/flight/polls")
    assert resp.status_code == 200
    assert resp.json() == {"polls": []}


def _make_real_link_card(runtime, order_id: int) -> int:
    """给蹲守单造一张真实来源的待确认卡（带预订链接），返回卡片 id。"""
    from datetime import timedelta

    from app.enums import OrderStatus
    from app.models import DecisionCard, DelegationOrder, MonitorEvent
    from app.services.clock import now_utc

    with runtime.session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        event = MonitorEvent(
            event_id=f"evt-real-api-{order_id}",
            source="flight",
            channel="official",
            type="price_drop",
            payload={
                "flight_no": "MU5108",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 250,
                "seats": 5,
                "depart_time": "20:10",
                "booking_url": "https://router.feizhu.com/real-link",
                "source_type": "real",
                "checked_at": "21:05",
            },
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=250,
            quantity=2,
            deadline_at=now_utc() + timedelta(minutes=15),
        )
        session.add(card)
        session.flush()
        return card.id


def _create_watching_flight(client) -> dict:
    spec = _spec_payload(client, "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效")
    order = client.post("/api/orders", json=spec).json()["order"]
    return client.post(f"/api/orders/{order['id']}/activate").json()["order"]


def test_real_link_payment_flow_via_api(client, runtime):
    order = _create_watching_flight(client)
    card_id = _make_real_link_card(runtime, order["id"])

    confirm = client.post(f"/api/cards/{card_id}/confirm").json()
    assert confirm["booking"]["mode"] == "booking_link"
    assert confirm["order"]["status"] == "awaiting_payment"
    assert confirm["order"]["payment"]["url"] == "https://router.feizhu.com/real-link"
    assert confirm["order"]["payment"]["total"] == 500

    done = client.post(f"/api/orders/{order['id']}/payment/confirm").json()
    assert done["done"] is True
    assert done["order"]["status"] == "executed"
    assert done["order"]["payment"] is None

    # 已成交后重复操作 → 409
    assert client.post(f"/api/orders/{order['id']}/payment/confirm").status_code == 409


def test_real_link_abandon_payment_returns_watching(client, runtime):
    order = _create_watching_flight(client)
    card_id = _make_real_link_card(runtime, order["id"])
    client.post(f"/api/cards/{card_id}/confirm")

    back = client.post(f"/api/orders/{order['id']}/payment/abandon").json()
    assert back["order"]["status"] == "watching"
    assert back["order"]["payment"] is None


def test_activate_triggers_first_targeted_refresh(client, runtime):
    """激活真实机票委托后立即后台触发一次定向查价（不等 30 分钟轮询）。"""
    spec = _spec_payload(
        client, "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效"
    )
    created = client.post("/api/orders", json=spec).json()["order"]

    class _RecordingPoller:
        def __init__(self):
            self.calls = []

        def refresh_order(self, order_id, wait_timeout=None, debounce_seconds=None):
            self.calls.append((order_id, wait_timeout))
            return {"order_id": order_id, "pending": True, "status": "accepted"}

    stub = _RecordingPoller()
    runtime.real_flight_poller = stub
    try:
        activated = client.post(f"/api/orders/{created['id']}/activate")
        assert activated.status_code == 200, activated.text
        body = activated.json()
        assert body["order"]["status"] == "watching"
        assert body["refresh"]["pending"] is True
        assert stub.calls == [(created["id"], 0.0)]
    finally:
        runtime.real_flight_poller = None
