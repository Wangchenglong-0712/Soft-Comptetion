"""数据源健康度与熔断测试（W3 创新点 15，FakeClock/FakeSource 零网络）。"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import OrderStatus
from app.main import create_app
from app.models import DecisionCard, DelegationOrder, SourceHealth
from app.services.clock import now_utc
from app.services.real_flight import RealFlightPoller
from app.services.source_health import SourceHealthTracker
from app.services.webhook import WebhookNotifier
from app.engines.monitor_engine import MonitorEngine

from test_real_flight import FakeFlyAISource, _flight, _watching_order_id


class FakeClock:
    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or now_utc().replace(microsecond=0)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


def _tracker(session_factory, clock, **overrides) -> SourceHealthTracker:
    defaults = dict(
        source="flyai",
        now_fn=clock,
        failure_threshold=3,
        failure_rate_threshold=0.5,
        window_size=10,
        window_min_samples=4,
        base_cooldown_seconds=60.0,
        max_backoff_factor=4.0,
    )
    defaults.update(overrides)
    return SourceHealthTracker(session_factory, **defaults)


# ---------- 健康记录与持久化 ----------


def test_health_records_success_failure_latency_and_persists(session_factory):
    clock = FakeClock()
    tracker = _tracker(session_factory, clock)

    first = tracker.record_success(latency_ms=120)
    assert first["state"] == "closed"
    assert first["consecutive_failures"] == 0
    assert first["last_success_at"] == clock.now.isoformat()
    assert first["avg_latency_ms"] == 120.0
    assert first["sample_count"] == 1

    clock.advance(seconds=30)
    tracker.record_success(latency_ms=80)
    status = tracker.status()
    assert status["avg_latency_ms"] == 100.0
    assert status["sample_count"] == 2
    assert status["window_samples"] == 2
    assert status["last_success_at"] == clock.now.isoformat()

    clock.advance(seconds=30)
    failed = tracker.record_failure(error="FlyAI 超时", latency_ms=40)
    assert failed["state"] == "closed"
    assert failed["consecutive_failures"] == 1
    assert failed["last_error"] == "FlyAI 超时"
    assert failed["last_failure_at"] == clock.now.isoformat()
    assert failed["avg_latency_ms"] == 80.0  # (120+80+40)/3
    assert failed["window_failures"] == 1
    assert failed["sample_count"] == 3

    # 持久化在 source_health 表；新实例仍能读到
    with session_factory() as session:
        row = session.get(SourceHealth, "flyai")
        assert row is not None
        assert row.consecutive_failures == 1
        assert row.last_error == "FlyAI 超时"
        assert row.avg_latency_ms == 80.0

    reopened = _tracker(session_factory, clock)
    persisted = reopened.status()
    assert persisted["consecutive_failures"] == 1
    assert persisted["sample_count"] == 3
    assert persisted["last_success_at"] == first["last_success_at"] or persisted["last_success_at"]


# ---------- 熔断状态机：连续失败 → open → half-open → 恢复 / 加倍退避 ----------


def test_consecutive_failures_open_backoff_half_open_and_recovery(session_factory):
    clock = FakeClock()
    alerts: list[dict] = []
    tracker = _tracker(
        session_factory,
        clock,
        failure_rate_threshold=1.0,
        window_min_samples=99,
        on_alert=alerts.append,
    )

    tracker.record_failure(error="err-1", latency_ms=10)
    tracker.record_failure(error="err-2", latency_ms=10)
    assert tracker.status()["state"] == "closed"
    clock.advance(seconds=1)
    opened = tracker.record_failure(error="err-3", latency_ms=10)
    assert opened["state"] == "open"
    assert opened["consecutive_failures"] == 3
    assert opened["backoff_factor"] == 1.0
    assert opened["next_probe_at"] == (clock.now + timedelta(seconds=60)).isoformat()
    assert opened["retry_after_seconds"] == 60.0
    assert alerts[-1]["event"] == "opened"

    denied = tracker.allow_request()
    assert denied.allowed is False
    assert denied.state == "open"
    assert 59 <= denied.retry_after_seconds <= 60

    clock.advance(seconds=30)
    assert tracker.allow_request().allowed is False
    clock.advance(seconds=31)  # 已到 next_probe_at
    status = tracker.status()
    assert status["state"] == "half_open"
    probe = tracker.allow_request()
    assert probe.allowed is True and probe.probe is True and probe.state == "half_open"
    # 半开试探期间，第二个调用方被拒绝（防并发试探）
    second = tracker.allow_request()
    assert second.allowed is False and second.state == "half_open"

    # 试探失败 → 回 open，退避 2×（120 秒）
    reopened = tracker.record_failure(error="probe-failed-1", latency_ms=10)
    assert reopened["state"] == "open"
    assert reopened["backoff_factor"] == 2.0
    assert reopened["next_probe_at"] == (clock.now + timedelta(seconds=120)).isoformat()
    assert alerts[-1]["event"] == "reopened"

    clock.advance(seconds=121)
    assert tracker.allow_request().probe is True
    third = tracker.record_failure(error="probe-failed-2", latency_ms=10)
    assert third["state"] == "open"
    assert third["backoff_factor"] == 4.0
    assert third["next_probe_at"] == (clock.now + timedelta(seconds=240)).isoformat()

    clock.advance(seconds=241)
    assert tracker.allow_request().probe is True
    capped = tracker.record_failure(error="probe-failed-3", latency_ms=10)
    assert capped["state"] == "open"
    assert capped["backoff_factor"] == 4.0  # 上限可配（默认 4×）
    assert capped["next_probe_at"] == (clock.now + timedelta(seconds=240)).isoformat()

    # 半开试探成功 → 恢复 closed，重置连续失败/退避/窗口
    clock.advance(seconds=241)
    assert tracker.allow_request().probe is True
    recovered = tracker.record_success(latency_ms=50)
    assert recovered["state"] == "closed"
    assert recovered["consecutive_failures"] == 0
    assert recovered["backoff_factor"] == 1.0
    assert recovered["next_probe_at"] is None
    assert recovered["window_samples"] == 1
    assert alerts[-1]["event"] == "recovered"
    assert tracker.allow_request().allowed is True

    # 新实例读取持久化的 closed 状态
    assert _tracker(session_factory, clock).status()["state"] == "closed"


def test_window_failure_rate_opens_circuit_without_consecutive_threshold(session_factory):
    clock = FakeClock()
    tracker = _tracker(
        session_factory,
        clock,
        failure_threshold=10,
        failure_rate_threshold=0.5,
        window_size=4,
        window_min_samples=4,
    )
    # 4 个样本中 2 次失败 → 失败率正好 0.5，不超过阈值，不触发
    tracker.record_success()
    tracker.record_failure(error="f1")
    tracker.record_success()
    status = tracker.record_failure(error="f2")
    assert status["state"] == "closed"
    assert status["failure_rate"] == 0.5
    assert status["consecutive_failures"] == 1
    # 第 5 个调用失败：窗口 [fail, success, fail, fail] = 3/4 = 0.75 > 0.5 → open
    opened = tracker.record_failure(error="f3")
    assert opened["state"] == "open"
    assert opened["consecutive_failures"] == 2  # 未达连续阈值，纯失败率触发
    assert opened["window_samples"] == 4
    assert opened["window_failures"] == 3
    assert opened["failure_rate"] == 0.75
    assert opened["backoff_factor"] == 1.0


def test_half_open_probe_mutex_blocks_concurrent_probe(session_factory):
    clock = FakeClock()
    tracker = _tracker(session_factory, clock, base_cooldown_seconds=5)
    for _ in range(3):
        tracker.record_failure(error="down")
    clock.advance(seconds=6)
    assert tracker.status()["state"] == "half_open"

    barrier = threading.Barrier(2)
    decisions = []
    lock = threading.Lock()

    def worker() -> None:
        barrier.wait(2)
        decision = tracker.allow_request()
        with lock:
            decisions.append(decision)

    threads = [threading.Thread(target=worker) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(3)

    assert len(decisions) == 2
    assert sum(1 for decision in decisions if decision.allowed and decision.probe) == 1
    assert sum(1 for decision in decisions if not decision.allowed) == 1
    # 未记录结果前，试探锁仍被占用
    assert tracker.allow_request().allowed is False
    tracker.record_success(latency_ms=10)
    assert tracker.allow_request().allowed is True


# ---------- 巡检器接入：熔断暂停、半开单次试探、失败不计费/不改通知价、Mock 不受影响 ----------


class SwitchSource:
    def __init__(self, flights: list[dict] | None) -> None:
        self.flights = flights
        self.fail = True
        self.calls: list[tuple[str, str, str]] = []

    def search_flights(self, origin: str, dest: str, date: str):
        self.calls.append((origin, dest, date))
        if self.fail:
            return None
        return [{**f, "date": date} for f in (self.flights or [])]


def test_poller_skips_when_open_and_recovers_via_single_probe(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=1000)
    clock = FakeClock()
    tracker = _tracker(session_factory, clock, base_cooldown_seconds=60)
    source = SwitchSource([_flight("ZH9494", 960)])
    poller = RealFlightPoller(session_factory, bus, source, health_tracker=tracker)

    # 连续 3 轮失败 → 触发熔断
    for _ in range(3):
        stats = poller.poll_once()
        assert stats["queries"] == 1 and stats["failed"] == 1 and stats["events"] == 0
    assert len(source.calls) == 3
    status = tracker.status()
    assert status["state"] == "open"
    assert status["consecutive_failures"] == 3

    # open 期间暂停真实巡检：不再调用数据源
    clock.advance(seconds=10)
    skipped = poller.poll_once()
    assert skipped["skipped"] is True
    assert skipped["queries"] == 0
    assert len(source.calls) == 3
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.WATCHING
        assert order.last_notified_price is None

    # 到期后半开试探一次，成功则恢复 closed 并正常推卡
    clock.advance(seconds=51)
    source.fail = False
    stats = poller.poll_once()
    assert stats == {"queries": 1, "events": 1, "failed": 0, "directs": 1}
    assert len(source.calls) == 4
    final = tracker.status()
    assert final["state"] == "closed"
    assert final["consecutive_failures"] == 0
    assert final["backoff_factor"] == 1.0

    with session_factory() as session:
        card = session.scalars(select(DecisionCard).where(DecisionCard.order_id == order_id)).one()
        assert card.source_note and "来源正常" in card.source_note
        assert session.get(DelegationOrder, order_id).status is OrderStatus.TRIGGERED


def test_poller_degraded_source_note_when_partial_query_fails(session_factory, bus):
    MonitorEngine(session_factory, bus)
    _watching_order_id(
        session_factory,
        budget=2000,
        conditions={
            "route": "福州-成都",
            "date_start": "2027-02-14",
            "date_end": "2027-02-15",
        },
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("ZH9494", 900)],
            ("福州", "成都", "2027-02-15"): None,
        }
    )
    clock = FakeClock()
    tracker = _tracker(session_factory, clock, failure_threshold=10)
    poller = RealFlightPoller(session_factory, bus, source, health_tracker=tracker)

    stats = poller.poll_once()
    assert stats["queries"] == 2
    assert stats["failed"] == 1
    assert stats["events"] == 1
    status = tracker.status()
    assert status["state"] == "closed"
    assert status["window_failures"] == 1
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert "数据源异常，已降级/稍后重试" in card.source_note
        # 失败不计费：只有成功命中那一条进入事件与通知价
        assert session.get(DelegationOrder, card.order_id).last_notified_price == 900


def test_failed_poll_does_not_update_last_notified_price(session_factory, bus):
    order_id = _watching_order_id(session_factory, budget=1000)
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        order.last_notified_price = 700
    source = SwitchSource([_flight("ZH9494", 500)])
    poller = RealFlightPoller(session_factory, bus, source)
    poller.poll_once()
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.last_notified_price == 700
        assert order.status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []


def test_mock_injection_unaffected_when_source_circuit_open(runtime):
    for _ in range(3):
        runtime.source_health.record_failure(error="down")
    assert runtime.source_health.status()["state"] == "open"

    with TestClient(
        create_app(runtime=runtime),
        headers={"X-Admin-Token": runtime.settings.admin_token},
    ) as client:
        spec = client.post(
            "/api/orders/parse",
            json={"text": "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"},
        ).json()["spec"]
        spec["user_id"] = "u_demo"
        order = client.post("/api/orders", json=spec).json()["order"]
        client.post(f"/api/orders/{order['id']}/activate")
        injected = client.post("/api/demo/inject/refund_exhibition")
        assert injected.status_code == 200
        cards = client.get("/api/cards").json()["cards"]
        assert len(cards) == 1
        assert cards[0]["status"] == "pending"


# ---------- 接口与告警 ----------


def test_health_api_admin_only_and_fields(client, runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        assert anon.get("/api/flight/health").status_code == 401

    runtime.source_health.record_success(latency_ms=88)
    runtime.source_health.record_failure(error="timeout", latency_ms=12)
    resp = client.get("/api/flight/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["default_source"] == "flyai"
    assert data["enabled"] is True
    assert len(data["sources"]) == 1
    source = data["sources"][0]
    for field in (
        "source",
        "state",
        "last_success_at",
        "consecutive_failures",
        "last_error",
        "avg_latency_ms",
        "sample_count",
        "next_probe_at",
        "backoff_factor",
        "failure_rate",
    ):
        assert field in source
    assert source["state"] == "closed"
    assert source["consecutive_failures"] == 1
    assert source["last_error"] == "timeout"
    assert source["avg_latency_ms"] == 50.0
    assert source["sample_count"] == 2


def test_source_alert_reaches_admin_ws_only(client, runtime):
    token = runtime.settings.admin_token
    with client.websocket_connect("/ws") as admin_ws:
        admin_ws.send_json({"type": "auth", "admin_token": token})
        assert admin_ws.receive_json()["type"] == "hello"
        for _ in range(3):
            runtime.source_health.record_failure(error="FlyAI down", latency_ms=20)
        msg = admin_ws.receive_json()
        assert msg["type"] == "source_health"
        assert msg["alert"]["event"] == "opened"
        assert msg["alert"]["source"] == "flyai"
        assert msg["alert"]["health"]["state"] == "open"


def test_source_alert_webhook_payload_and_format():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"errcode": 0})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    notifier = WebhookNotifier(
        "https://open.feishu.cn/open-apis/bot/v2/hook/test", http=http
    )
    alert = {
        "type": "source_health",
        "event": "opened",
        "source": "flyai",
        "occurred_at": "2026-12-21T10:00:00",
        "message": "数据源 flyai 触发熔断；退避 1.0×",
        "health": {"state": "open", "consecutive_failures": 3},
    }
    assert notifier.send_source_alert(alert) is True
    body = json.loads(captured[0].content.decode("utf-8"))
    assert body["msg_type"] == "text"  # 飞书格式自动转换
    assert "【替你等 · 数据源告警】" in body["content"]["text"]
    assert "触发熔断" in body["content"]["text"]
