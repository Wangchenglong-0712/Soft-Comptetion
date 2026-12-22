"""乘客类型（成人/儿童/婴儿）票价、税费与规则引擎测试。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.card_generator import CardGenerator
from app.engines.executor import Executor
from app.engines.monitor_engine import MonitorEngine
from app.engines.rule_engine import MatchLevel, RuleEngine
from app.enums import OrderCategory, OrderStatus
from app.models import DecisionCard, MonitorEvent
from app.services.clock import now_utc
from app.services.flight_fees import (
    FlightFeeRule,
    compute_passenger_fares,
    passenger_fares_from_event,
    summarize_passenger_fares,
)
from app.services.order_service import OrderService
from app.services.real_flight import RealFlightPoller
from app.services.trip_legs import (
    budget_scope,
    passenger_counts,
    passenger_seats_from_conditions,
)

from factories import make_order
from test_real_flight import FakeFlyAISource, _watching_order_id


@pytest.fixture()
def executor(session_factory, bus):
    from app.mock import MockFlightService, MockRestaurantService, MockTicketService

    return Executor(
        session_factory,
        {
            OrderCategory.TICKET: MockTicketService(session_factory, bus),
            OrderCategory.RESTAURANT: MockRestaurantService(session_factory, bus),
            OrderCategory.FLIGHT: MockFlightService(session_factory, bus),
        },
        payment_timeout_minutes=60,
    )


# ---------- 票价/税费计算 ----------


def test_passenger_fares_adult_child_infant_rules():
    # 福州-成都 长航线：成人票面 700 + 机建 50 + 燃油 150
    breakdown = compute_passenger_fares(700, [("福州", "成都")], adults=2, children=1, infants=1)
    lines = {line["type"]: line for line in breakdown["lines"]}
    assert lines["adult"]["unit_final_price"] == 900
    # 儿童：票面 50%=350，免机建，燃油 50%=75 → 425
    assert lines["child"]["unit_ticket_price"] == 350
    assert lines["child"]["unit_airport_fee"] == 0
    assert lines["child"]["unit_fuel_surcharge"] == 75
    assert lines["child"]["unit_final_price"] == 425
    # 婴儿：票面 10%=70，免疫建/燃油 → 70（不占座）
    assert lines["infant"]["unit_final_price"] == 70
    assert breakdown["passengers"] == {
        "adults": 2, "children": 1, "infants": 1, "seats": 3, "travelers": 4,
    }
    assert breakdown["total_ticket_price"] == 700 * 2 + 350 + 70
    assert breakdown["total_airport_fee"] == 100
    assert breakdown["total_fuel_surcharge"] == 150 * 2 + 75
    assert breakdown["total_price"] == 900 * 2 + 425 + 70 == 2295
    text = summarize_passenger_fares(breakdown)
    assert "估算总价 ¥2295" in text and "2 成人" in text and "1 儿童" in text and "1 婴儿" in text


def test_passenger_fares_short_route_and_custom_rule():
    breakdown = compute_passenger_fares(500, [("福州", "上海")], adults=1, children=1)
    lines = {line["type"]: line for line in breakdown["lines"]}
    # 短航线成人燃油 80 → 儿童燃油 40
    assert lines["adult"]["unit_fuel_surcharge"] == 80
    assert lines["child"]["unit_fuel_surcharge"] == 40
    assert lines["child"]["unit_final_price"] == 250 + 40 == 290
    assert "infant" not in lines

    custom = FlightFeeRule(child_ticket_factor=0.6, infant_ticket_factor=0.2, child_fuel_factor=1.0)
    custom_breakdown = compute_passenger_fares(
        1000, [("福州", "成都")], custom, adults=1, children=1, infants=1
    )
    custom_lines = {line["type"]: line for line in custom_breakdown["lines"]}
    assert custom_lines["child"]["unit_ticket_price"] == 600
    assert custom_lines["child"]["unit_fuel_surcharge"] == 150
    assert custom_lines["infant"]["unit_ticket_price"] == 200


def test_passenger_fares_from_event_uses_ticket_and_fee_fields():
    payload = {
        "price": 900,
        "ticket_price": 700,
        "airport_fee": 50,
        "fuel_surcharge": 150,
    }
    breakdown = passenger_fares_from_event(payload, adults=2, children=1, infants=1)
    assert breakdown["total_price"] == 2295
    # 无税费明细的 Mock/旧事件：price 当作票面成本，儿童 50%、婴儿 10%
    mock = passenger_fares_from_event({"price": 500}, adults=2, children=1)
    assert mock["total_price"] == 500 * 2 + 250


# ---------- 条件校验与数量联动 ----------


def test_api_passenger_mix_normalizes_quantity_and_budget_scope(client):
    resp = client.post(
        "/api/orders",
        json={
            "target": "福州-成都",
            "category": "flight",
            "conditions": {
                "route": "福州-成都",
                "date": "2027-02-14",
                "adults": 2,
                "children": 1,
                "infants": 1,
            },
            "quantity": 1,  # 会被占座数（2+1）覆盖
            "budget_max": 2300,
            "user_id": "u_demo",
        },
    )
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["quantity"] == 3
    cond = order["conditions"]
    assert (cond["adults"], cond["children"], cond["infants"]) == ("2", "1", "1")
    assert cond["budget_scope"] == "total"


def test_api_rejects_invalid_passenger_mix(client):
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 2300,
        "user_id": "u_demo",
    }
    bad = [
        {"adults": 0, "children": 0, "infants": 0},
        {"adults": 1, "children": 0, "infants": 2},  # 婴儿超过成人
        {"adults": "x", "children": 0, "infants": 0},
        {"children": -1},
        {"budget_scope": "total"},  # 总预算但未填乘客构成
        {"budget_scope": "weird", "adults": 1},
    ]
    for patch in bad:
        resp = client.post(
            "/api/orders", json={**base, "conditions": {**base["conditions"], **patch}}
        )
        assert resp.status_code == 422, (patch, resp.text)


def test_order_service_update_passenger_mix_updates_quantity(session_factory):
    orders = OrderService(session_factory)
    from app.engines.order_parser import ParsedOrderSpec

    order = orders.create_from_spec(
        ParsedOrderSpec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=2000,
        ),
        user_id="u_a",
    )
    orders.activate(order.id)
    updated, changes = orders.update_order(
        order.id,
        {"adults": "2", "children": "1", "infants": "0", "budget_scope": "total"},
        text="改为两大一小",
        parse_mode="structured",
    )
    assert updated.quantity == 3
    assert changes["quantity"] == [1, 3]
    assert passenger_counts(updated) == (2, 1, 0)
    assert budget_scope(updated) == "total"
    assert passenger_seats_from_conditions(updated.conditions) == 3


# ---------- 规则引擎与决策卡/付款闭环 ----------


def test_rule_engine_total_budget_and_no_partial_for_passenger_mix():
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都",
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "adults": "2",
            "children": "1",
            "infants": "1",
            "budget_scope": "total",
        },
        quantity=3,
        budget_max=2300,
    )
    event = {
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": "MU5108",
            "route": "福州-成都",
            "date": "2027-02-14",
            "price": 900,
            "ticket_price": 700,
            "airport_fee": 50,
            "fuel_surcharge": 150,
            "seats": 5,
            "depart_time": "10:00",
        },
    }
    result = RuleEngine().evaluate(order, event)
    assert result.passed is True
    assert result.match_level is MatchLevel.FULL
    joined = " ".join(result.reasons)
    assert "估算总价 ¥2295" in joined and "总预算 ¥2300" in joined and "2 成人" in joined

    # 超总预算 → 拦截
    order.budget_max = 2000
    blocked = RuleEngine().evaluate(order, event)
    assert blocked.passed is False
    assert any("超出总预算" in v and "2295" in v for v in blocked.violations)

    # 余票不足 3 座：带儿童/婴儿的订单不支持部分成交
    order.budget_max = 3000
    short_event = {**event, "payload": {**event["payload"], "seats": 2}}
    short = RuleEngine().evaluate(order, short_event)
    assert short.passed is False
    assert short.match_level is MatchLevel.NONE
    assert any("余票不足" in v and "不支持拆座" in v for v in short.violations)


def test_poller_and_card_compute_passenger_total_and_payment_total(session_factory, bus, executor):
    order_id = _watching_order_id(
        session_factory,
        budget=2300,
        quantity=3,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "adults": "2",
            "children": "1",
            "infants": "1",
            "budget_scope": "total",
            "live_only": "true",
        },
    )
    MonitorEngine(session_factory, bus, card_generator=CardGenerator())
    flight = {
        "flight_no": "MU5108",
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "10:00",
        "date": "",
        "price": 900,
        "ticket_price": 700,
        "airport_fee": 50,
        "fuel_surcharge": 150,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 180,
        "dep_airport": "福州长乐",
        "arr_airport": "成都天府",
        "booking_url": "https://router.feizhu.com/mu5108",
    }
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [flight]})
    stats = RealFlightPoller(session_factory, bus, source).poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        event = session.scalars(select(MonitorEvent)).one()
        assert event.payload["total_price"] == 2295
        assert event.payload["passenger_fares"]["total_price"] == 2295
        card = session.scalars(select(DecisionCard)).one()
        assert card.quantity == 3
        assert "2成人 + 1儿童 + 1婴儿" in card.title
        assert card.passenger_breakdown["total_price"] == 2295
        assert card.passenger_breakdown["passengers"]["travelers"] == 4
        assert any("估算总价 ¥2295" in r for r in card.reasons)
        card_id = card.id

    # 确认后待付款总额 = 整单估算总价（而非成人单价 × 座位数）
    _, order, booking = executor.confirm_card(card_id)
    assert order.status is OrderStatus.AWAITING_PAYMENT
    assert order.payment_total == 2295
    assert order.payment_quantity == 3
    assert booking["total_price"] == 2295
    order, done = executor.confirm_payment(order_id)
    assert done is True and order.status is OrderStatus.EXECUTED


def test_poller_skips_passenger_order_over_total_budget(session_factory, bus):
    _watching_order_id(
        session_factory,
        budget=2000,  # 估算总价 2295 > 2000
        quantity=3,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "adults": "2",
            "children": "1",
            "infants": "1",
            "budget_scope": "total",
            "live_only": "true",
        },
    )
    MonitorEngine(session_factory, bus)
    flight = {
        "flight_no": "MU5108",
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "10:00",
        "date": "",
        "price": 900,
        "ticket_price": 700,
        "airport_fee": 50,
        "fuel_surcharge": 150,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 180,
        "dep_airport": "福州长乐",
        "arr_airport": "成都天府",
        "booking_url": "https://router.feizhu.com/mu5108",
    }
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [flight]})
    stats = RealFlightPoller(session_factory, bus, source).poll_once()
    assert stats["events"] == 0
    with session_factory() as session:
        assert session.scalars(select(DecisionCard)).all() == []
