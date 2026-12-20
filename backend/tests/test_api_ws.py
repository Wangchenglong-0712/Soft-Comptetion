"""WebSocket 实时推送测试：管理员端收全量、按角色鉴权。"""

TICKET_TEXT = "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"


def _create_watching_order(client) -> None:
    spec = client.post("/api/orders/parse", json={"text": TICKET_TEXT}).json()["spec"]
    spec["user_id"] = "u_demo"
    order = client.post("/api/orders", json=spec).json()["order"]
    client.post(f"/api/orders/{order['id']}/activate")


def _drain(ws, expected_types: set[str], limit: int = 10) -> list[dict]:
    """收到全部期望类型的消息为止。"""
    messages: list[dict] = []
    seen: set[str] = set()
    for _ in range(limit):
        msg = ws.receive_json()
        messages.append(msg)
        if msg["type"] in expected_types:
            seen.add(msg["type"])
        if seen == expected_types:
            break
    return messages


def test_ws_hello_and_card_broadcast(client, runtime):
    _create_watching_order(client)
    token = runtime.settings.admin_token

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "admin_token": token})
        hello = ws.receive_json()
        assert hello["type"] == "hello"
        assert hello["role"] == "admin"

        client.post("/api/demo/inject/refund_exhibition")

        messages = _drain(ws, {"card", "event"})
        by_type = {m["type"]: m for m in messages}

        card_msg = by_type["card"]
        assert "退票出现" in card_msg["card"]["title"]
        assert card_msg["card"]["price"] == 180

        event_msg = by_type["event"]
        assert event_msg["event"]["channel"] == "official"


def test_ws_blocked_broadcast_for_scalper(client, runtime):
    _create_watching_order(client)
    token = runtime.settings.admin_token

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "admin_token": token})
        ws.receive_json()  # hello

        client.post("/api/demo/inject/scalper_high_price")
        messages = _drain(ws, {"blocked", "event"})

        by_type = {m["type"]: m for m in messages}
        blocked_msg = by_type["blocked"]
        assert any("渠道" in v for v in blocked_msg["violations"])
        assert blocked_msg["price"] == 450


def test_ws_card_update_after_confirm(client, runtime):
    _create_watching_order(client)
    client.post("/api/demo/inject/refund_exhibition")
    card = client.get("/api/cards").json()["cards"][0]
    token = runtime.settings.admin_token

    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "admin_token": token})
        ws.receive_json()  # hello
        client.post(f"/api/cards/{card['id']}/confirm")

        messages = _drain(ws, {"card_update"})
        update = next(m for m in messages if m["type"] == "card_update")
        assert update["card_status"] == "confirmed"
        assert update["order_status"] == "executed"
