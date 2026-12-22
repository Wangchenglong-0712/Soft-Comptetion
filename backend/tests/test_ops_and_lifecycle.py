"""运维指标、列表分页过滤与数据生命周期清理测试（零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.metrics import normalize_path
from app.models import (
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    NotificationDelivery,
)
from app.services.retention import prune_old_data

FLIGHT_TEXT = "帮我蹲明天福州到成都的晚班机票，预算800，两张，直飞"


def test_metrics_endpoint_exposes_prometheus_metrics(client):
    assert client.get("/health").status_code == 200
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    text = resp.text
    assert "wingwatch_up 1" in text
    assert 'wingwatch_http_requests_total{method="GET",path="/health",status="200"}' in text
    assert "wingwatch_outbox_deliveries" in text
    assert "wingwatch_ws_connections" in text
    assert "wingwatch_source_health_state" in text
    assert "wingwatch_real_flight_enabled" in text
    # 路径归一化，防止订单 id 等高基数标签
    assert normalize_path("/api/orders/123/receipts") == "/api/orders/{id}/receipts"
    assert normalize_path("/api/orders/99") == "/api/orders/{id}"


def test_orders_and_receipts_support_filter_and_pagination(client):
    created_ids = []
    for idx in range(3):
        spec = client.post("/api/orders/parse", json={"text": FLIGHT_TEXT}).json()["spec"]
        spec["target"] = f"{spec['target']}-{idx}"
        spec["user_id"] = f"u_page_{idx}"
        created = client.post("/api/orders", json=spec)
        assert created.status_code == 200, created.text
        created_ids.append(created.json()["order"]["id"])
    # 激活第一条，产生回执；取消第三条
    assert client.post(f"/api/orders/{created_ids[0]}/activate").status_code == 200
    assert client.post(f"/api/orders/{created_ids[2]}/cancel").status_code == 200

    page1 = client.get("/api/orders", params={"limit": 2, "offset": 0}).json()
    assert page1["total"] == 3 and len(page1["orders"]) == 2
    assert page1["limit"] == 2 and page1["offset"] == 0
    page2 = client.get("/api/orders", params={"limit": 2, "offset": 2}).json()
    assert len(page2["orders"]) == 1 and page2["total"] == 3

    watching = client.get("/api/orders", params={"status": "watching"}).json()
    assert watching["total"] == 1
    assert watching["orders"][0]["status"] == "watching"
    cancelled = client.get("/api/orders", params={"status": "cancelled"}).json()
    assert cancelled["total"] == 1
    assert client.get("/api/orders", params={"status": "nope"}).status_code == 422
    assert client.get("/api/orders", params={"category": "nope"}).status_code == 422

    receipts = client.get("/api/receipts", params={"limit": 1, "offset": 1}).json()
    assert receipts["total"] >= 3
    assert len(receipts["receipts"]) == 1 and receipts["offset"] == 1


def test_users_me_verifies_credentials_for_identity_recovery(user_client):
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    me = user_client.get("/api/users/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["user_id"] == reg["user_id"]
    assert me.json()["created_at_local"]
    assert user_client.get("/api/users/me").status_code == 401
    bad = user_client.get(
        "/api/users/me", headers={"X-User-Id": reg["user_id"], "X-User-Secret": "wrong"}
    )
    assert bad.status_code == 401


def test_retention_prune_dry_run_then_delete(session_factory):
    now = datetime(2026, 12, 22, 12, 0, 0)
    old = now - timedelta(days=100)
    fresh = now - timedelta(days=10)
    with session_factory.begin() as session:
        session.add_all(
            [
                FlightPollLog(route="福州-成都", query_date="2027-02-14", created_at=old),
                FlightPollLog(route="福州-成都", query_date="2027-02-15", created_at=fresh),
                FlightPriceSnapshot(
                    route="福州-成都", date="2027-02-14", min_price=700, checked_at=old
                ),
                FlightPriceSnapshot(
                    route="福州-成都", date="2027-02-15", min_price=750, checked_at=fresh
                ),
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-14", price=700, observed_at=old
                ),
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-15", price=750, observed_at=fresh
                ),
                NotificationDelivery(
                    channel="webhook",
                    kind="decision_card",
                    target="https://hook.example/x",
                    payload={},
                    status="sent",
                    updated_at=old,
                    created_at=old,
                ),
                NotificationDelivery(
                    channel="webhook",
                    kind="decision_card",
                    target="https://hook.example/y",
                    payload={},
                    status="pending",
                    updated_at=old,
                    created_at=old,
                ),
            ]
        )
    dry = prune_old_data(session_factory, days=90, dry_run=True, now_fn=lambda: now)
    assert dry["dry_run"] is True
    assert dry["total"] == 4
    assert dry["deleted"] == {
        "flight_poll_logs": 1,
        "flight_price_snapshots": 1,
        "flight_offer_snapshots": 1,
        "notification_deliveries": 1,
    }
    # dry-run 不删除
    assert prune_old_data(session_factory, days=90, dry_run=True, now_fn=lambda: now)["total"] == 4

    actual = prune_old_data(session_factory, days=90, dry_run=False, now_fn=lambda: now)
    assert actual["total"] == 4
    with session_factory() as session:
        assert len(session.query(FlightPollLog).all()) == 1
        assert len(session.query(FlightPriceSnapshot).all()) == 1
        assert len(session.query(FlightOfferSnapshot).all()) == 1
        # 未发送的 pending outbox 不会被清理
        remaining = session.query(NotificationDelivery).all()
        assert len(remaining) == 1 and remaining[0].status == "pending"
