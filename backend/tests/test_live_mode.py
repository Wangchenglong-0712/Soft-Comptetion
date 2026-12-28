"""真实模式（live-only）测试：用户端结构化委托不吃 Mock 事件、不落演示订单、只走真实链接。

覆盖：
- live_only 委托忽略管理员 Mock 注入；真实飞猪事件正常触发；
- 真实卡确认后进入待付款并给飞猪官方链接；付款回填真实订单号进入回执与日历；
- 真实事件缺少官方链接时绝不降级到 Mock 下单（回蹲守 + 失败回执）；
- 用户端结构化创建 + 立即查真实价接口 + 公开运行状态接口。
"""

from __future__ import annotations

from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.main import create_app
from app.models import DecisionCard, DelegationOrder, MonitorEvent, Receipt
from app.services.clock import now_utc

ROUTE = "福州-成都"
DATE = "2027-02-14"


def _live_order_payload(user_id: str = "u_demo", **overrides) -> dict:
    payload = {
        "target": ROUTE,
        "category": "flight",
        "conditions": {"route": ROUTE, "date": DATE, "live_only": "true"},
        "quantity": 1,
        "budget_max": 1000,
        "alternatives": [],
        "raw_text": "",
        "parse_mode": "rules",
        "user_id": user_id,
        "valid_until": (now_utc() + timedelta(days=5)).isoformat() + "Z",
    }
    payload.update(overrides)
    return payload


def _create_live_watching(client, user_id: str = "u_demo") -> dict:
    created = client.post("/api/orders", json=_live_order_payload(user_id=user_id))
    assert created.status_code == 200, created.text
    order = created.json()["order"]
    activated = client.post(f"/api/orders/{order['id']}/activate")
    assert activated.status_code == 200, activated.text
    return activated.json()["order"]


def _publish_real_event(runtime, event_id: str, payload: dict) -> None:
    full_payload = {
        "flight_no": "ZH9494",
        "route": ROUTE,
        "date": DATE,
        "price": 820,
        "seats": 2,
        "depart_time": "20:00",
        "airline": "深航",
        "journey_type": "直达",
        "cabin_class": "经济舱",
        "source_type": "real",
        "checked_at": "21:05",
        **payload,
    }
    with runtime.session_factory.begin() as session:
        session.add(
            MonitorEvent(
                event_id=event_id,
                source=EventSource.FLIGHT,
                channel=EventChannel.OFFICIAL,
                type=EventType.PRICE_DROP,
                payload=full_payload,
                occurred_at=now_utc(),
            )
        )
    runtime.bus.publish(
        {
            "event_id": event_id,
            "source": "flight",
            "channel": "official",
            "type": "price_drop",
            "payload": full_payload,
        }
    )


def test_live_order_ignores_mock_then_real_link_payment_and_calendar(client, runtime):
    order = _create_live_watching(client)
    assert order["conditions"]["live_only"] == "true"

    # 管理员注入 Mock 演示事件：真实模式委托完全无感（无卡、无回执、不改状态）
    assert client.post("/api/demo/inject/flight_price_drop").status_code == 200
    assert client.get("/api/cards").json()["cards"] == []
    actions = [
        r["action"] for r in client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    ]
    assert actions == ["created", "activated"]
    assert client.get(f"/api/orders/{order['id']}").json()["order"]["status"] == "watching"

    # 真实飞猪事件（带官方预订链接）正常触发决策卡
    _publish_real_event(
        runtime,
        "evt-real-live-001",
        {"price": 860, "flight_no": "ZH9494", "booking_url": "https://router.feizhu.com/live-zh9494"},
    )
    cards = client.get("/api/cards").json()["cards"]
    assert len(cards) == 1
    card = cards[0]
    assert card["price"] == 860
    assert card["order_id"] == order["id"]

    # 确认 → 真实链接模式：进入待付款，给飞猪官方链接，绝不产生 Mock 订单
    confirmed = client.post(f"/api/cards/{card['id']}/confirm").json()
    assert confirmed["booking"]["mode"] == "booking_link"
    assert confirmed["order"]["status"] == "awaiting_payment"
    assert confirmed["order"]["payment"]["url"] == "https://router.feizhu.com/live-zh9494"
    assert confirmed["order"]["payment"]["total"] == 860
    with runtime.session_factory() as session:
        assert session.scalars(select(DecisionCard)).one().status is CardStatus.CONFIRMED
        assert session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.EXECUTED)
        ).all() == []
        # 真实模式没有落到 Mock 机票库存/下单
        assert session.get(DelegationOrder, order["id"]).payment_url is not None

    # 用户在飞猪付款后回填真实订单号 → 写回执并进入日历
    paid = client.post(
        f"/api/orders/{order['id']}/payment/confirm",
        json={"order_no": "FL-REAL-8899"},
    )
    assert paid.status_code == 200, paid.text
    assert paid.json()["done"] is True
    assert paid.json()["order"]["status"] == "executed"

    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    confirmed_receipt = next(r for r in receipts if r["action"] == "payment_confirmed")
    assert confirmed_receipt["detail"]["order_no"] == "FL-REAL-8899"
    assert confirmed_receipt["detail"]["channel"] == "fliggy_official"

    ics = client.get(f"/api/orders/{order['id']}/calendar.ics")
    assert ics.status_code == 200
    assert "FL-REAL-8899" in ics.text
    assert "官方订单: FL-REAL-8899" in ics.text
    verified = client.get(f"/api/orders/{order['id']}/receipts/verify").json()
    assert verified["valid"] is True


def test_live_order_without_booking_link_never_falls_back_to_mock(client, runtime):
    order = _create_live_watching(client)
    _publish_real_event(
        runtime,
        "evt-real-no-link",
        {"price": 860, "flight_no": "ZH9494", "booking_url": ""},
    )
    card = client.get("/api/cards").json()["cards"][0]
    assert card["order_id"] == order["id"]

    resp = client.post(f"/api/cards/{card['id']}/confirm")
    assert resp.status_code == 409
    assert "不会用演示订单代替" in resp.json()["detail"]

    fresh = client.get(f"/api/orders/{order['id']}").json()["order"]
    assert fresh["status"] == "watching"
    cards = client.get("/api/cards").json()["cards"]
    assert cards[0]["status"] == "expired"
    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    failed = [r for r in receipts if r["action"] == "execution_failed"]
    assert failed and "不会用演示订单代替" in failed[-1]["detail"]["reason"]
    assert not any(r["action"] == "executed" for r in receipts)
    verified = client.get(f"/api/orders/{order['id']}/receipts/verify").json()
    assert verified["valid"] is True


class _StubPoller:
    def __init__(self) -> None:
        self.calls = 0

    def poll_once(self) -> dict:
        self.calls += 1
        return {
            "queries": 0,
            "events": 0,
            "failed": 0,
            "directs": 0,
            "skipped": True,
            "circuit_state": "open",
            "retry_after_seconds": 60.0,
        }


def test_structured_create_refresh_endpoint_and_public_status(client, runtime):
    order = _create_live_watching(client)
    with runtime.session_factory() as session:
        row = session.get(DelegationOrder, order["id"])
        assert row.conditions["live_only"] == "true"
        assert row.category is OrderCategory.FLIGHT

    # 公开状态接口：匿名可读，只暴露数据源就绪信息，不含管理口令/密钥
    with TestClient(create_app(runtime=runtime)) as anon:
        status_resp = anon.get("/api/status")
        assert status_resp.status_code == 200
        status = status_resp.json()
        assert status["live_only"] is True
        assert status["real_flight_enabled"] is False  # 测试 runtime 默认不连真实巡检
        assert status["real_flight_poller_ready"] is False
        assert status["source"] == "flyai"
        assert "admin" not in str(status).lower() and "secret" not in str(status).lower()
        # 匿名不能触发；管理员在未启用真实巡检时得到明确 409
        assert anon.post(f"/api/orders/{order['id']}/refresh").status_code == 401
    assert client.post(f"/api/orders/{order['id']}/refresh").status_code == 409

    # 注入桩巡检器：立即查真实价走真实巡检器 → 返回 stats + 健康快照
    stub = _StubPoller()
    runtime.real_flight_poller = stub
    try:
        refreshed = client.post(f"/api/orders/{order['id']}/refresh")
        assert refreshed.status_code == 200, refreshed.text
        data = refreshed.json()
        assert data["stats"]["skipped"] is True
        assert data["source_health"]["source"] == "flyai"
        assert stub.calls == 1
        assert client.get("/api/status").json()["real_flight_poller_ready"] is True
    finally:
        runtime.real_flight_poller = None

    # 非机票委托不支持真实查价；不存在 404
    ticket = client.post(
        "/api/orders",
        json={
            "target": "艺术展",
            "category": "ticket",
            "conditions": {"date": DATE},
            "quantity": 1,
            "user_id": "u_demo",
            "valid_until": (now_utc() + timedelta(days=5)).isoformat() + "Z",
        },
    ).json()["order"]
    assert client.post(f"/api/orders/{ticket['id']}/refresh").status_code == 409
    assert client.post("/api/orders/99999/refresh").status_code == 404


def test_status_reports_missing_real_source_cli(client, runtime, monkeypatch):
    """poller 存在但 FlyAI CLI 不存在时，不能向用户误报“真实价格源已启用”。"""
    from app.services.real_flight import FlyAISource

    class _SourcePoller:
        def __init__(self, source):
            self._source = source

    monkeypatch.setattr(runtime.settings, "real_flight_enabled", True)
    runtime.real_flight_poller = _SourcePoller(FlyAISource("definitely-missing-flyai-cli.exe"))
    try:
        status = client.get("/api/status").json()
        assert status["real_flight_enabled"] is True
        assert status["real_flight_poller_ready"] is True
        assert status["real_flight_source_ready"] is False
        assert status["real_flight_source_reason"] == "flyai_cli_missing"
        assert status["real_flight_ready"] is False
        assert "definitely-missing-flyai-cli.exe" in status["real_flight_source_detail"]
    finally:
        runtime.real_flight_poller = None
