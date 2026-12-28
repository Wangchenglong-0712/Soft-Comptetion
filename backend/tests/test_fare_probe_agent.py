"""AI 模拟下单核价智能体测试（零网络）：页面观察提取、AI 证据护栏、API/工具、轮询接入。"""

from __future__ import annotations

from datetime import timedelta

import httpx
import pytest
from pydantic import ValidationError

from app.api.serialize import card_out
from app.config import Settings
from app.engines.monitor_engine import MonitorEngine
from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
)
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.clock import now_utc
from app.services.fare_probe_agent import (
    CheckoutPageProbe,
    FareProbeAgent,
    extract_checkout_observation,
)
from app.services.real_flight import RealFlightPoller

REAL_PAGE_HTML = """
<html><head><title>订单确认 - 飞猪</title></head>
<body>
  <div>票面价 ¥800</div>
  <div>机场建设费 ¥50</div>
  <div>燃油附加费 ¥120</div>
  <div>合计 ¥970</div>
</body></html>
"""

LOGIN_WALL_HTML = """
<html><head><title>福州 ⇀ 成都</title></head>
<body>loading.... 登录飞猪 解锁精准报价 立即登录</body></html>
"""


class FakeFareLLM:
    model = "fake-fare-llm"

    def __init__(self, result):
        self.result = result
        self.calls: list[dict] = []

    def chat_json(self, system_prompt, user_prompt, temperature=0.0):
        self.calls.append(
            {"system": system_prompt, "user": user_prompt, "temperature": temperature}
        )
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _http(html_text: str, *, status: int = 200, calls: list | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(
            status,
            text=html_text,
            headers={"content-type": "text/html; charset=utf-8"},
        )

    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def _seed_order_with_card(
    session_factory,
    *,
    user_id: str = "u_fee",
    ticket_price: int = 800,
    estimate_price: int = 1000,
    booking_url: str = "https://router.feizhu.com/multi/webview?url=test",
    budget_max: int = 1300,
):
    now = now_utc()
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id=user_id,
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={
                "route": "福州-成都",
                "date": "2027-02-14",
                "live_only": "true",
                "adults": 1,
            },
            quantity=1,
            budget_max=budget_max,
            valid_until=now + timedelta(days=3),
            status=OrderStatus.TRIGGERED,
        )
        session.add(order)
        session.flush()
        event = MonitorEvent(
            event_id=f"evt-fee-{order.id}",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={
                "flight_no": "MU5108",
                "airline": "东航",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": estimate_price,
                "ticket_price": ticket_price,
                "airport_fee": 50,
                "fuel_surcharge": 150,
                "tax": 0,
                "seats": 3,
                "source_type": "real",
                "source_health": "healthy",
                "checked_at": "10:00",
                "booking_url": booking_url,
            },
            occurred_at=now,
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order.id,
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=estimate_price,
            ticket_price=ticket_price,
            airport_fee=50,
            fuel_surcharge=150,
            tax=0,
            fare_source="local_rule",
            quantity=1,
            deadline_at=now + timedelta(minutes=15),
            alternatives=[],
            comparisons=[],
            reasons=[],
            status=CardStatus.PENDING,
        )
        session.add(card)
        session.flush()
        return order.id, card.id


def _settings(**overrides) -> Settings:
    base = {
        "database_url": "sqlite://",
        "deepseek_api_key": None,
        "ai_vision_api_key": None,
        "gaode_api_key": None,
        "real_flight_enabled": False,
        "background_sweeper_enabled": False,
    }
    base.update(overrides)
    return Settings(_env_file=None, **base)


# ---------- 页面观察与费用提取 ----------


def test_extract_checkout_observation_verified_and_login_wall():
    verified = extract_checkout_observation(
        REAL_PAGE_HTML,
        url="https://example.test/confirm",
        status=200,
        quoted_ticket_price=800,
    )
    assert verified["verified"] is True
    assert verified["total"] == 970
    assert verified["airport_fee"] == 50
    assert verified["fuel_surcharge"] == 120
    assert verified["login_required"] is False
    assert any("燃油附加费" in item for item in verified["evidence"])

    # JSON 形态（下单页内嵌数据）
    embedded = extract_checkout_observation(
        '{"ticketPrice":"800","airportFee":50,"fuelSurcharge":170,"totalPrice":"1020"}',
        url="https://example.test/api/confirm",
        status=200,
        quoted_ticket_price=800,
    )
    assert embedded["verified"] is True
    assert embedded["total"] == 1020
    assert embedded["fuel_surcharge"] == 170

    login = extract_checkout_observation(
        LOGIN_WALL_HTML,
        url="https://outfliggys.m.taobao.com/app/trip/rx-traffic/pages/ota",
        status=200,
        quoted_ticket_price=800,
    )
    assert login["verified"] is False
    assert login["total"] is None
    assert login["login_required"] is True
    assert "登录" in login["note"]

    # 异常高价（与票面价差距过大）不能当作已核验总价
    absurd = extract_checkout_observation(
        "<html><body>合计 ¥99999</body></html>",
        url="https://example.test/confirm",
        status=200,
        quoted_ticket_price=800,
    )
    assert absurd["verified"] is False


def test_checkout_page_probe_invalid_url_and_http_error():
    settings = _settings()
    probe = CheckoutPageProbe(settings, http=_http(LOGIN_WALL_HTML, status=503))
    invalid = probe.probe("javascript:alert(1)", quoted_ticket_price=800)
    assert invalid["verified"] is False and invalid["error"] == "invalid_url"
    # 非官方域名与内网地址一律拒绝（SSRF 防护）
    blocked = probe.probe("https://example.test/confirm", quoted_ticket_price=800)
    assert blocked["verified"] is False and blocked["error"] == "host_not_allowed"
    assert probe.probe("http://127.0.0.1:8000/internal")["error"] == "private_or_local_host"
    assert probe.probe("http://169.254.169.254/latest/meta-data")["error"] == "private_or_local_host"
    broken = probe.probe("https://router.feizhu.com/confirm", quoted_ticket_price=800)
    assert broken["verified"] is False and "503" in broken["note"]


# ---------- 智能体核价：官方页实测 / 登录阻塞 / AI 证据护栏 ----------


def test_fare_probe_agent_uses_official_page_verified_fees_and_cache(session_factory):
    order_id, _ = _seed_order_with_card(session_factory)
    calls: list[str] = []
    agent = FareProbeAgent(
        _settings(fare_probe_cache_ttl_seconds=600),
        session_factory=session_factory,
        http=_http(REAL_PAGE_HTML, calls=calls),
    )
    result = agent.probe_order(order_id, user_id="u_fee")
    assert result["fare_source"] == "official_page"
    assert result["fare_source_label"] == "官方下单页实测"
    assert result["verified"] is True
    assert result["needs_login"] is False
    assert (result["ticket_price"], result["airport_fee"], result["fuel_surcharge"]) == (
        800,
        50,
        120,
    )
    assert result["price_per_person"] == 970
    assert result["total_price"] == 970
    assert result["ai_model"] is None
    step_names = [step["name"] for step in result["steps"]]
    assert "probe_checkout" in step_names
    assert "estimate_fees" not in step_names
    assert calls == [
        "https://router.feizhu.com/multi/webview?url=test",
    ]

    reused = agent.probe_order(order_id, user_id="u_fee")
    assert reused["cached"] is True and reused["price_per_person"] == 970
    assert calls == ["https://router.feizhu.com/multi/webview?url=test"]

    refreshed = agent.probe_order(order_id, user_id="u_fee", force_refresh=True)
    assert refreshed["cached"] is False and len(calls) == 2


def test_fare_probe_agent_login_wall_ai_estimate_and_evidence_guardrail(session_factory):
    order_id, _ = _seed_order_with_card(session_factory)
    # 1) 页面需要登录 → AI 沿用公开基准估算（50/150），置信度必须降为 low
    llm = FakeFareLLM(
        {
            "airport_fee": 50,
            "fuel_surcharge": 150,
            "tax": 0,
            "confidence": "high",
            "reason": "页面提示登录，按公开标准保守估算",
            "evidence_quotes": [],
        }
    )
    agent = FareProbeAgent(
        _settings(), session_factory=session_factory, http=_http(LOGIN_WALL_HTML), llm=llm
    )
    result = agent.probe_order(order_id, user_id="u_fee")
    assert result["fare_source"] == "ai_estimate"
    assert result["verified"] is False
    assert result["needs_login"] is True
    assert result["confidence"] == "low"
    assert result["ai_model"] == "fake-fare-llm"
    assert result["price_per_person"] == 1000
    assert len(llm.calls) == 1
    assert "登录飞猪" in llm.calls[0]["user"]

    # 2) AI 给出无页面证据支撑的非基准费用 → 护栏拒绝并回退本地规则
    bad_llm = FakeFareLLM(
        {
            "airport_fee": 50,
            "fuel_surcharge": 999,
            "tax": 0,
            "confidence": "high",
            "reason": "编造",
        }
    )
    agent_bad = FareProbeAgent(
        _settings(),
        session_factory=session_factory,
        http=_http(LOGIN_WALL_HTML),
        llm=bad_llm,
    )
    fallback = agent_bad.probe_order(order_id, user_id="u_fee", force_refresh=True)
    assert fallback["fare_source"] == "local_rule"
    assert fallback["verified"] is False
    assert fallback["price_per_person"] == 1000
    assert "缺少页面证据" in (fallback["fallback_reason"] or "")
    assert any(step["status"] == "error" for step in fallback["steps"])


def test_fare_probe_agent_accepts_ai_fee_from_page_evidence(session_factory):
    order_id, _ = _seed_order_with_card(session_factory)
    page = "<html><body>页面提示：燃油附加费 120 元（登录后展示合计）</body></html>"
    llm = FakeFareLLM(
        {
            "airport_fee": 50,
            "fuel_surcharge": 120,
            "tax": 0,
            "confidence": "medium",
            "reason": "页面公开文本显示燃油附加费 120 元",
            "evidence_quotes": ["燃油附加费 120 元（登录后展示合计）"],
        }
    )
    agent = FareProbeAgent(
        _settings(), session_factory=session_factory, http=_http(page), llm=llm
    )
    result = agent.probe_order(order_id, user_id="u_fee")
    assert result["fare_source"] == "ai_estimate"
    assert result["verified"] is False
    assert result["fuel_surcharge"] == 120
    assert result["price_per_person"] == 970
    assert result["confidence"] == "medium"
    assert any("120" in item for item in result["evidence"])


# ---------- API 权限、审计与智能体工具 ----------


def test_fare_probe_api_ownership_cache_and_audit(user_client, runtime):
    reg_a = user_client.post("/api/users/register").json()
    headers_a = {"X-User-Id": reg_a["user_id"], "X-User-Secret": reg_a["user_secret"]}
    reg_b = user_client.post("/api/users/register").json()
    headers_b = {"X-User-Id": reg_b["user_id"], "X-User-Secret": reg_b["user_secret"]}
    order_id, _ = _seed_order_with_card(
        runtime.session_factory, user_id=reg_a["user_id"]
    )
    runtime.fare_probe = FareProbeAgent(
        _settings(fare_probe_cache_ttl_seconds=600),
        session_factory=runtime.session_factory,
        http=_http(REAL_PAGE_HTML),
        audit=runtime.ai_audit,
    )

    other = user_client.post(f"/api/orders/{order_id}/fare-probe", headers=headers_b)
    assert other.status_code == 404

    first = user_client.post(f"/api/orders/{order_id}/fare-probe", headers=headers_a)
    assert first.status_code == 200, first.text
    probe = first.json()["probe"]
    assert probe["fare_source"] == "official_page"
    assert probe["price_per_person"] == 970
    assert probe["cached"] is False

    second = user_client.post(f"/api/orders/{order_id}/fare-probe", headers=headers_a)
    assert second.json()["probe"]["cached"] is True

    refreshed = user_client.post(
        f"/api/orders/{order_id}/fare-probe?refresh=1", headers=headers_a
    )
    assert refreshed.json()["probe"]["cached"] is False

    invocations = runtime.ai_audit.list_invocations(
        user_id=reg_a["user_id"], limit=20
    )["invocations"]
    fare_invs = [row for row in invocations if row["purpose"] == "fare_probe"]
    assert fare_invs
    assert fare_invs[0]["detail"]["fare_source"] == "official_page"
    assert fare_invs[0]["output_summary"].startswith("官方下单页实测")


def test_agent_local_planner_probe_fare_total_tool(user_client, runtime):
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    order_id, _ = _seed_order_with_card(runtime.session_factory, user_id=reg["user_id"])
    runtime.fare_probe = FareProbeAgent(
        _settings(),
        session_factory=runtime.session_factory,
        http=_http(LOGIN_WALL_HTML),
    )

    resp = user_client.post(
        "/api/agent/run",
        json={"text": f"模拟下单看看 #{order_id} 的真实费用"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "completed"
    assert "AI 模拟下单核价" in body["reply"]
    assert "本地规则估算" in body["reply"]
    assert "¥1000" in body["reply"] or "¥1000/人" in body["reply"]
    assert any(step.get("name") == "probe_fare_total" for step in body["steps"])
    assert body["guardrails"]["passed"] is True
    # 只读工具，不生成待确认方案
    assert body["proposals"] == []


# ---------- 真实巡检命中接入 ----------


class _FakeSource:
    def __init__(self, flights):
        self.flights = flights

    def search_flights(self, origin, dest, date):
        return [dict(item) for item in self.flights]


class _FakeFareProbe:
    def __init__(self, price: int = 1040, *, error: Exception | None = None):
        self.price = price
        self.error = error
        self.calls: list[dict] = []

    def probe_quote(self, quote, **kwargs):
        self.calls.append({"quote": dict(quote), **kwargs})
        if self.error is not None:
            raise self.error
        return {
            "ticket_price": 800,
            "airport_fee": 50,
            "fuel_surcharge": self.price - 850,
            "tax": 0,
            "price_per_person": self.price,
            "fare_source": "official_page",
            "fare_verified": True,
            "fare_source_label": "官方下单页实测",
            "verified": True,
        }


def _flight_quote(price: int = 1000) -> dict:
    return {
        "flight_no": "MU5108",
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "20:05",
        "arr_time": "23:05",
        "date": "2027-02-14",
        "price": price,
        "ticket_price": 800,
        "airport_fee": 50,
        "fuel_surcharge": 150,
        "tax": 0,
        "fare_source": "local_rule",
        "fare_verified": False,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 180,
        "stops": 0,
        "fare_tier": "economy_standard",
        "dep_airport": "长乐国际机场",
        "arr_airport": "天府机场",
        "booking_url": "https://router.feizhu.com/multi/webview?url=test",
    }


def _watching_order(session_factory, *, budget: int = 1100) -> int:
    now = now_utc()
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id="u_demo",
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=budget,
            valid_until=now + timedelta(days=3),
            status=OrderStatus.WATCHING,
        )
        session.add(order)
        session.flush()
        return order.id


def test_poller_uses_fare_probe_on_hit_and_persists_card_source(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order(session_factory, budget=1100)
    probe = _FakeFareProbe(1040)
    poller = RealFlightPoller(
        session_factory,
        bus,
        _FakeSource([_flight_quote()]),
        fare_probe=probe,
    )
    stats = poller.poll_once()
    assert stats["events"] == 1
    assert len(probe.calls) == 1
    assert probe.calls[0]["route"] == "福州-成都"
    assert probe.calls[0]["date"] == "2027-02-14"

    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.TRIGGERED
        event_row = session.query(MonitorEvent).one()
        assert event_row.payload["price"] == 1040
        assert event_row.payload["fare_source"] == "official_page"
        assert event_row.payload["fare_verified"] is True
        assert event_row.payload["fare_source_label"] == "官方下单页实测"
        card = session.query(DecisionCard).one()
        assert card.price == 1040
        assert card.fare_source == "official_page"
        assert "费用：官方下单页实测" in card.source_note
        assert card_out(card)["fare_source"] == "official_page"


def test_poller_verified_fee_can_block_over_budget_card_and_survives_probe_error(
    session_factory, bus
):
    MonitorEngine(session_factory, bus)
    # 本地估算 1000 在预算 1020 内，但官方页实测 1040 超预算 → 不应生成决策卡
    order_id = _watching_order(session_factory, budget=1020)
    poller = RealFlightPoller(
        session_factory,
        bus,
        _FakeSource([_flight_quote()]),
        fare_probe=_FakeFareProbe(1040),
    )
    poller.poll_once()
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING
        assert session.query(DecisionCard).all() == []

    # 核价异常不影响主链路：仍按本地估算触发
    order_id2 = _watching_order(session_factory, budget=1100)
    poller2 = RealFlightPoller(
        session_factory,
        bus,
        _FakeSource([_flight_quote()]),
        fare_probe=_FakeFareProbe(error=RuntimeError("probe boom")),
    )
    stats = poller2.poll_once()
    assert stats["events"] >= 1
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id2).status is OrderStatus.TRIGGERED


# ---------- 配置边界 ----------


def test_fare_probe_settings_defaults_and_bounds():
    settings = _settings()
    assert settings.fare_probe_enabled is True
    assert settings.fare_probe_on_hit_enabled is True
    assert settings.fare_probe_cache_ttl_seconds == 900
    assert settings.fare_probe_rate_limit_per_minute == 6
    with pytest.raises(ValidationError):
        _settings(fare_probe_timeout_seconds=0)
    with pytest.raises(ValidationError):
        _settings(fare_probe_max_page_chars=50)
