"""运维指标、列表分页过滤与数据生命周期清理测试（零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.metrics import normalize_path
from app.models import (
    AdminSession,
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    NotificationDelivery,
    RateLimitEvent,
)
from app.services.rate_limit import RateLimiter
from app.services.retention import prune_old_data
from app.services.scheduler_lock import SchedulerLock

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


def test_multi_device_transfer_code_claims_new_token_and_keeps_old_device(user_client):
    # 设备 A 注册并创建一条委托
    reg_a = user_client.post("/api/users/register").json()
    headers_a = {"X-User-Id": reg_a["user_id"], "X-User-Secret": reg_a["user_secret"]}
    spec = user_client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲明天福州到成都的机票，预算800"},
        headers=headers_a,
    ).json()["spec"]
    spec["user_id"] = reg_a["user_id"]
    order = user_client.post("/api/orders", json=spec, headers=headers_a).json()["order"]
    assert order["user_id"] == reg_a["user_id"]

    # 未登录不能生成迁移码
    assert user_client.post("/api/users/transfer/code").status_code == 401
    code_resp = user_client.post("/api/users/transfer/code", headers=headers_a)
    assert code_resp.status_code == 200
    code = code_resp.json()["transfer_code"]["code"]
    assert len(code) == 6

    # 设备 B 无凭证凭迁移码领取新设备令牌
    claimed = user_client.post(
        "/api/users/transfer/claim", json={"code": code, "label": "device-B"}
    )
    assert claimed.status_code == 200
    reg_b = claimed.json()
    assert reg_b["user_id"] == reg_a["user_id"]
    assert reg_b["user_secret"] != reg_a["user_secret"]
    headers_b = {"X-User-Id": reg_b["user_id"], "X-User-Secret": reg_b["user_secret"]}

    # 新设备可看到同一份委托；旧设备仍然有效
    orders_b = user_client.get(f"/api/orders?user_id={reg_b['user_id']}", headers=headers_b)
    assert orders_b.status_code == 200
    assert [item["id"] for item in orders_b.json()["orders"]] == [order["id"]]
    assert user_client.get("/api/users/me", headers=headers_a).status_code == 200
    assert user_client.get("/api/users/me", headers=headers_b).status_code == 200

    # 迁移码一次性：再次领取失败
    reused = user_client.post("/api/users/transfer/claim", json={"code": code})
    assert reused.status_code == 400


def test_transfer_code_expires_and_bad_code_rejected(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    code = user_client.post("/api/users/transfer/code", headers=headers).json()["transfer_code"]["code"]
    from app.models import UserTransferCode

    with runtime.session_factory.begin() as session:
        row = session.get(UserTransferCode, code)
        row.expires_at = row.expires_at.replace(year=row.expires_at.year - 1)
    expired = user_client.post("/api/users/transfer/claim", json={"code": code})
    assert expired.status_code == 400
    assert user_client.post("/api/users/transfer/claim", json={"code": "ZZZZZZ"}).status_code == 400


def test_scheduler_lock_mutual_exclusion_expiry_and_release(session_factory):
    clock = [datetime(2026, 12, 22, 10, 0, 0)]
    lock_a = SchedulerLock(session_factory, owner="proc-a", now_fn=lambda: clock[0])
    lock_b = SchedulerLock(session_factory, owner="proc-b", now_fn=lambda: clock[0])
    assert lock_a.acquire("background:sweeper", ttl_seconds=10) is True
    assert lock_b.acquire("background:sweeper", ttl_seconds=10) is False
    # 同 owner 可重入续租
    assert lock_a.acquire("background:sweeper", ttl_seconds=10) is True
    # 过期后其他进程可接管
    clock[0] += timedelta(seconds=11)
    assert lock_b.acquire("background:sweeper", ttl_seconds=10) is True
    assert lock_a.renew("background:sweeper", ttl_seconds=10) is False
    assert lock_a.release("background:sweeper") is False
    assert lock_b.release("background:sweeper") is True
    assert lock_a.acquire("background:sweeper", ttl_seconds=10) is True


def test_sweeper_and_poller_skip_when_cross_process_lock_held(session_factory, bus):
    from app.services.real_flight import RealFlightPoller
    from app.services.sweeper import Sweeper

    clock = [datetime(2026, 12, 22, 10, 0, 0)]
    holder = SchedulerLock(session_factory, owner="other-process", now_fn=lambda: clock[0])
    assert holder.acquire("background:sweeper", ttl_seconds=60) is True
    assert holder.acquire("background:real_flight", ttl_seconds=60) is True
    sweeper = Sweeper(
        session_factory,
        notifier=type("N", (), {"push_card_update": lambda *a, **k: None})(),
        scheduler_lock=SchedulerLock(session_factory, owner="this-process", now_fn=lambda: clock[0]),
        lock_ttl_seconds=60,
    )
    stats = sweeper.sweep_once()
    assert stats["skipped_locked"] is True

    class Source:
        def search_flights(self, origin, dest, date):
            raise AssertionError("锁被占用时不应调用数据源")

    poller = RealFlightPoller(
        session_factory,
        bus,
        Source(),
        health_enabled=False,
        scheduler_lock=SchedulerLock(session_factory, owner="this-process", now_fn=lambda: clock[0]),
        lock_ttl_seconds=60,
    )
    poll_stats = poller.poll_once()
    assert poll_stats["skipped_locked"] is True
    holder.release("background:sweeper")
    holder.release("background:real_flight")


def test_database_rate_limiter_shared_across_instances(session_factory):
    clock = [1000.0]
    limiter_a = RateLimiter(
        clock=lambda: clock[0], session_factory=session_factory, backend="database"
    )
    limiter_b = RateLimiter(
        clock=lambda: clock[0], session_factory=session_factory, backend="database"
    )
    assert limiter_a.backend == "database"
    assert limiter_a.allow("llm:1.2.3.4", limit=2, window_seconds=60) is True
    assert limiter_b.allow("llm:1.2.3.4", limit=2, window_seconds=60) is True
    # 另一实例（模拟另一进程）看到相同窗口计数，第三次超限
    assert limiter_b.allow("llm:1.2.3.4", limit=2, window_seconds=60) is False
    assert limiter_a.allow("llm:1.2.3.4", limit=2, window_seconds=60) is False
    # 窗口滑过后恢复
    clock[0] += 61
    assert limiter_b.allow("llm:1.2.3.4", limit=2, window_seconds=60) is True
    limiter_a.reset()
    assert limiter_b.allow("llm:1.2.3.4", limit=2, window_seconds=60) is True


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
                RateLimitEvent(bucket_key="old-bucket", ts=now.timestamp() - 100 * 86400),
                RateLimitEvent(bucket_key="fresh-bucket", ts=now.timestamp() - 10 * 86400),
                AdminSession(
                    jti="old-session",
                    actor="admin",
                    created_at=old,
                    expires_at=old + timedelta(hours=12),
                ),
                AdminSession(
                    jti="fresh-session",
                    actor="admin",
                    created_at=fresh,
                    expires_at=fresh + timedelta(hours=12),
                ),
            ]
        )
    dry = prune_old_data(session_factory, days=90, dry_run=True, now_fn=lambda: now)
    assert dry["dry_run"] is True
    assert dry["total"] == 6
    assert dry["deleted"] == {
        "flight_poll_logs": 1,
        "flight_price_snapshots": 1,
        "flight_offer_snapshots": 1,
        "order_poll_diagnostics": 0,
        "notification_channel_events": 0,
        "notification_deliveries": 1,
        "monitor_events": 0,
        "rate_limit_events": 1,
        "admin_sessions": 1,
    }
    # dry-run 不删除
    assert prune_old_data(session_factory, days=90, dry_run=True, now_fn=lambda: now)["total"] == 6

    actual = prune_old_data(session_factory, days=90, dry_run=False, now_fn=lambda: now)
    assert actual["total"] == 6
    with session_factory() as session:
        assert len(session.query(FlightPollLog).all()) == 1
        assert len(session.query(FlightPriceSnapshot).all()) == 1
        assert len(session.query(FlightOfferSnapshot).all()) == 1
        # 未发送的 pending outbox 不会被清理
        remaining = session.query(NotificationDelivery).all()
        assert len(remaining) == 1 and remaining[0].status == "pending"
        assert [row.bucket_key for row in session.query(RateLimitEvent).all()] == ["fresh-bucket"]
        assert [row.jti for row in session.query(AdminSession).all()] == ["fresh-session"]
