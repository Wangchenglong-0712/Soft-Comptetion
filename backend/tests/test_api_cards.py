"""卡片 API 闭环测试：注入 → 决策卡 → 确认成交 / 拒绝回蹲 / 部分成交。"""

TICKET_TEXT = "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"
FLIGHT_TEXT = "帮我蹲2月14日MU5108的机票，预算800，两张，出现先问我，2月13日前有效"


def _create_watching_order(client, text: str) -> dict:
    spec = client.post("/api/orders/parse", json={"text": text}).json()["spec"]
    spec["user_id"] = "u_demo"
    order = client.post("/api/orders", json=spec).json()["order"]
    return client.post(f"/api/orders/{order['id']}/activate").json()["order"]


def test_full_flow_inject_confirm_execute(client):
    """演示高光主链路：挂机 → 注入退票 → 手机一键确认 → 成交。"""
    order = _create_watching_order(client, TICKET_TEXT)

    event = client.post("/api/demo/inject/refund_exhibition").json()["event"]
    assert event["channel"] == "official"

    cards = client.get("/api/cards").json()["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["status"] == "pending"
    assert card["order_target"] == "梵高光影艺术展"
    assert 0 < card["remaining_seconds"] <= 15 * 60

    confirmed = client.post(f"/api/cards/{card['id']}/confirm").json()
    assert confirmed["order"]["status"] == "executed"
    assert confirmed["card"]["status"] == "confirmed"
    booking = confirmed["booking"]
    assert booking["order_no"].startswith("TK-")
    assert booking["total_price"] == 360

    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    actions = [r["action"] for r in receipts]
    assert actions == ["created", "activated", "matched", "confirmed", "executed"]

    # 二次确认被拒
    assert client.post(f"/api/cards/{card['id']}/confirm").status_code == 409


def test_reject_returns_to_watching(client):
    _create_watching_order(client, TICKET_TEXT)
    client.post("/api/demo/inject/refund_exhibition")

    card = client.get("/api/cards").json()["cards"][0]
    rejected = client.post(f"/api/cards/{card['id']}/reject").json()
    assert rejected["card"]["status"] == "rejected"
    assert rejected["order"]["status"] == "watching"


def test_flight_one_left_partial_accept_then_complete(client):
    """机票只剩一张：部分成交回蹲 → 再来一张 → 全部成交。"""
    order = _create_watching_order(client, FLIGHT_TEXT)

    client.post("/api/demo/inject/flight_one_left")
    card = client.get("/api/cards").json()["cards"][0]
    assert "仅剩 1 张" in card["title"]

    partial = client.post(f"/api/cards/{card['id']}/confirm").json()
    assert partial["order"]["status"] == "watching"
    assert partial["order"]["quantity"] == 1  # 自动更新：继续蹲第二张
    assert partial["booking"]["total_price"] == 780

    # 再来一张 → 新决策卡 → 确认 → 全部成交
    client.post("/api/demo/inject/flight_one_left")
    card2 = client.get("/api/cards").json()["cards"][0]
    assert card2["id"] != card["id"]

    done = client.post(f"/api/cards/{card2['id']}/confirm").json()
    assert done["order"]["status"] == "executed"
    assert done["order"]["quantity"] == 0  # 剩余需求清零

    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    actions = [r["action"] for r in receipts]
    assert actions.count("executed") == 2
    assert "updated" in actions  # 部分成交的自动更新留痕


def test_scalper_injection_blocked_not_card(client):
    """黄牛事件：无决策卡、订单不动、BLOCKED 回执可见。"""
    order = _create_watching_order(client, TICKET_TEXT)

    client.post("/api/demo/inject/scalper_high_price")

    assert client.get("/api/cards").json()["cards"] == []
    order_now = client.get(f"/api/orders/{order['id']}").json()["order"]
    assert order_now["status"] == "watching"

    receipts = client.get("/api/receipts").json()["receipts"]
    blocked = [r for r in receipts if r["action"] == "blocked"]
    assert len(blocked) == 1
    violations = blocked[0]["detail"]["violations"]
    assert any("渠道" in v for v in violations)
    assert any("预算" in v for v in violations)


def test_demo_reset_clears_everything(client):
    _create_watching_order(client, TICKET_TEXT)
    client.post("/api/demo/inject/refund_exhibition")

    assert client.post("/api/demo/reset").status_code == 200
    assert client.get("/api/orders").json()["orders"] == []
    assert client.get("/api/cards").json()["cards"] == []
    assert client.get("/api/receipts").json()["receipts"] == []


def test_demo_seed_presets_showcase_orders(client):
    """一键预置：3 条机票蹲守单（u_seed），不挡现场演示。"""
    seeded = client.post("/api/demo/seed").json()
    assert seeded["status"] == "seeded"
    assert len(seeded["orders"]) == 3

    orders = client.get("/api/orders").json()["orders"]
    assert len(orders) == 3
    assert all(o["status"] == "watching" for o in orders)
    assert all(o["user_id"] == "u_seed" for o in orders)
    assert all(o["category"] == "flight" for o in orders)
    targets = {o["target"] for o in orders}
    assert "MU5108 福州-成都" in targets
    assert "MU5209 福州-成都" in targets
    assert "福州-成都" in targets  # 航线级蹲守（不限航班）

    # 预置后现场用户 u_demo 仍可正常创建（一人一单按用户隔离）
    demo_order = _create_watching_order(client, TICKET_TEXT)
    assert demo_order["status"] == "watching"


def test_calendar_ics_export_after_execution(client):
    order = _create_watching_order(client, TICKET_TEXT)
    client.post("/api/demo/inject/refund_exhibition")
    card = client.get("/api/cards").json()["cards"][0]
    client.post(f"/api/cards/{card['id']}/confirm")

    resp = client.get(f"/api/orders/{order['id']}/calendar.ics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/calendar")
    assert "BEGIN:VCALENDAR" in resp.text
    assert "TK-" in resp.text  # 官方订单号随行
    assert "梵高光影艺术展" in resp.text

    # 未成交订单不给日历
    order2 = _create_watching_order(client, FLIGHT_TEXT)
    assert client.get(f"/api/orders/{order2['id']}/calendar.ics").status_code == 409
    assert client.get("/api/orders/999/calendar.ics").status_code == 404


def test_short_window_card_times_out_and_releases(client):
    """deadline_minutes=0 注入 → 手动触发清扫 → 卡片过期、订单回蹲守。"""
    order = _create_watching_order(client, TICKET_TEXT)

    client.post("/api/demo/inject/refund_exhibition?deadline_minutes=0")
    card = client.get("/api/cards").json()["cards"][0]
    assert card["remaining_seconds"] == 0

    stats = client.post("/api/demo/sweep").json()["stats"]
    assert stats["cards_expired"] == 1

    assert client.get(f"/api/orders/{order['id']}").json()["order"]["status"] == "watching"
    refreshed = client.get("/api/cards").json()["cards"][0]
    assert refreshed["status"] == "expired"

    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    assert receipts[-1]["action"] == "card_expired"


def test_inject_without_deadline_uses_default_window(client):
    _create_watching_order(client, TICKET_TEXT)
    client.post("/api/demo/inject/refund_exhibition")
    card = client.get("/api/cards").json()["cards"][0]
    assert 14 * 60 <= card["remaining_seconds"] <= 15 * 60
