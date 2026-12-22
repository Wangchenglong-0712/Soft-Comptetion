"""行程模型扩展测试：多程/缺口程、往返灵活日期窗口、行李额/退改签约束。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.card_generator import CardGenerator
from app.engines.executor import Executor
from app.engines.monitor_engine import MonitorEngine
from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.calendar import build_order_ics
from app.services.clock import now_utc
from app.services.flight_fees import compute_flight_fees
from app.services.itinerary import collect_bookings
from app.services.order_service import OrderService
from app.services.price_forecast import PriceForecastService
from app.services.price_trend import build_price_trend
from app.services.real_flight import FlyAISource, RealFlightPoller
from app.services.reminder_assistant import resolve_trip_dates
from app.services.trip_legs import (
    all_legs_fulfilled,
    leg_budget,
    leg_definitions,
    leg_remaining,
    paid_legs,
    trip_legs,
)

from factories import make_order
from test_real_flight import FakeFlyAISource, _flight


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


def _create_flight_order(session_factory, *, conditions, quantity=1, budget_max=900, target="福州-成都"):
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target=target,
            conditions=conditions,
            quantity=quantity,
            budget_max=budget_max,
            valid_until=now_utc() + timedelta(days=30),
        )
        session.add(order)
        session.flush()
        return order.id


def _real_payload(flight_no, route, date, price, seats=5, depart="10:00", **extra):
    return {
        "flight_no": flight_no,
        "route": route,
        "date": date,
        "price": price,
        "seats": seats,
        "depart_time": depart,
        "duration_min": 150,
        "booking_url": f"https://router.feizhu.com/{flight_no}",
        "source_type": "real",
        **extra,
    }


def _trigger_card(session_factory, order_id, *, event_id, payload):
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id=event_id,
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload=payload,
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title=f"{payload.get('flight_no')}：降价出现！",
            price=payload["price"],
            quantity=min(payload.get("seats", 1), 2),
            deadline_at=now_utc() + timedelta(minutes=15),
        )
        session.add(card)
        session.flush()
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        return card.id


# ---------- 校验：多程 / 往返灵活窗口 ----------


def test_api_accepts_multi_leg_open_jaw_and_persists_normalized_legs(client):
    payload = {
        "target": "多程 福州-成都-西安",
        "category": "flight",
        "conditions": {
            "legs": [
                {"route": "福州-成都", "date": "2027-02-14", "budget_max": 800, "quantity": 1},
                {"route": "成都-西安", "date_start": "2027-02-18", "date_end": "2027-02-20", "budget_max": 600, "quantity": 2},
            ]
        },
        "quantity": 1,
        "budget_max": 500,
        "user_id": "u_demo",
    }
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 200, resp.text
    cond = resp.json()["order"]["conditions"]
    assert [leg["id"] for leg in cond["legs"]] == ["leg1", "leg2"]
    assert cond["route"] == "福州-成都"
    assert cond["date"] == "2027-02-14"
    assert cond["legs"][1]["budget_max"] == "600" and cond["legs"][1]["quantity"] == "2"


def test_api_rejects_invalid_multi_leg_shapes(client):
    base = {
        "target": "多程",
        "category": "flight",
        "conditions": {},
        "quantity": 1,
        "budget_max": 900,
        "user_id": "u_demo",
    }
    bad_legs = [
        [{"route": "福州-成都", "date": "2027-02-14"}],  # 只有一程
        [{"route": "福州-成都", "date": "2027-02-14"}] * 5,  # 超过 4 程
        [
            {"route": "福州-成都", "date": "2020-01-01"},
            {"route": "成都-西安", "date": "2027-02-18"},
        ],  # 过去日期
        [
            {"route": "福州-成都", "date_start": "2027-02-10", "date_end": "2027-03-10"},
            {"route": "成都-西安", "date": "2027-02-18"},
        ],  # 窗口超 14 天
        [
            {"route": "福州-成都", "date": "2027-02-14", "quantity": 0},
            {"route": "成都-西安", "date": "2027-02-18"},
        ],
        [
            {"route": "福州-成都", "date": "2027-02-14", "id": "same"},
            {"route": "成都-西安", "date": "2027-02-18", "id": "same"},
        ],
        [
            {"route": "福州-东京", "date": "2027-02-14"},
            {"route": "成都-西安", "date": "2027-02-18"},
        ],
    ]
    for legs in bad_legs:
        resp = client.post("/api/orders", json={**base, "conditions": {"legs": legs}})
        assert resp.status_code == 422, (legs, resp.text)


def test_api_accepts_roundtrip_flexible_date_windows(client):
    payload = {
        "target": "福州-成都 往返",
        "category": "flight",
        "conditions": {
            "route": "福州-成都",
            "round_trip": "1",
            "date_start": "2027-02-14",
            "date_end": "2027-02-16",
            "back_route": "成都-福州",
            "back_date_start": "2027-02-20",
            "back_date_end": "2027-02-22",
        },
        "quantity": 1,
        "budget_max": 900,
        "user_id": "u_demo",
    }
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 200, resp.text
    order_id = resp.json()["order"]["id"]
    assert order_id
    # 规范：去程/回程窗口同时保留
    cond = resp.json()["order"]["conditions"]
    assert cond["date_start"] == "2027-02-14" and cond["date_end"] == "2027-02-16"
    assert cond["back_date_start"] == "2027-02-20" and cond["back_date_end"] == "2027-02-22"


def test_api_rejects_bad_roundtrip_windows(client):
    base = {
        "target": "福州-成都 往返",
        "category": "flight",
        "conditions": {
            "route": "福州-成都",
            "round_trip": "1",
            "back_route": "成都-福州",
        },
        "quantity": 1,
        "budget_max": 900,
        "user_id": "u_demo",
    }
    bad_conditions = [
        {"date": "2027-02-14", "back_date": "2027-02-10"},  # 回程早于去程
        {"date_start": "2027-02-14", "date_end": "2027-02-16", "back_date": "2027-02-13"},  # 回程早于去程最早日
        {"date_start": "2027-02-14", "back_date_start": "2027-02-20"},  # 窗口缺结束日
        {"date": "2027-02-14", "back_date_start": "2027-02-20", "back_date_end": "2027-03-20"},  # 回程窗口超 14 天
    ]
    for patch in bad_conditions:
        resp = client.post(
            "/api/orders", json={**base, "conditions": {**base["conditions"], **patch}}
        )
        assert resp.status_code == 422, (patch, resp.text)


# ---------- 多程：巡检 / 卡片 / 分程付款 / 日历提醒 ----------


def test_multi_leg_poller_uses_per_leg_budget_quantity_and_tracks_progress(
    session_factory, bus, executor
):
    order_id = _create_flight_order(
        session_factory,
        conditions={
            "legs": [
                {"id": "leg1", "route": "福州-成都", "date": "2027-02-14", "budget_max": "800", "quantity": "1"},
                {"id": "leg2", "route": "成都-西安", "date": "2027-02-18", "budget_max": "600", "quantity": "2"},
            ],
            "route": "福州-成都",
            "date": "2027-02-14",
        },
        quantity=1,
        budget_max=500,  # 订单级默认预算比 leg1 低：验证按程预算覆盖生效
    )
    MonitorEngine(session_factory, bus)
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("MU1001", 750)],
            ("成都", "西安", "2027-02-18"): [_flight("MU2002", 580, seats=2)],
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)
    stats = poller.poll_once()
    assert stats["queries"] == 2
    assert stats["events"] == 1  # 第一程先触发；第二程等这一程处理完
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert "第1程" in card.title
        assert card.quantity == 1

    # 拒绝第一程卡片 → 回蹲守；下一轮触发第二程（数量按程=2，预算按程=600）
    with session_factory.begin() as session:
        session.get(DecisionCard, card.id).status = CardStatus.REJECTED
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
        order = session.get(DelegationOrder, order_id)
        assert leg_budget(order, "leg1") == 800 and leg_budget(order, "leg2") == 600
        assert [d["id"] for d in leg_definitions(order)] == ["leg1", "leg2"]

    poller.poll_once()
    # 确认为第二程准备的卡片不参与后续流程
    with session_factory.begin() as session:
        second = session.scalars(
            select(DecisionCard).order_by(DecisionCard.id.desc())
        ).first()
        assert "第2程" in second.title
        assert second.quantity == 2 and second.price == 580
        second.status = CardStatus.REJECTED
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING

    # 第一程走真实链接付款：仅 leg1 计为已付款，订单继续蹲第二程
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-leg1-pay",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload=_real_payload("MU1001", "福州-成都", "2027-02-14", 750, leg="leg1"),
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title="第1程 福州-成都：降价出现！",
            price=750,
            quantity=1,
            deadline_at=now_utc() + timedelta(minutes=15),
        )
        session.add(card)
        session.flush()
        order = session.get(DelegationOrder, order_id)
        order.status = OrderStatus.TRIGGERED
        card_id = card.id
    executor.confirm_card(card_id)
    order, done = executor.confirm_payment(order_id)
    assert done is False
    assert order.status is OrderStatus.WATCHING
    assert order.leg_progress.get("leg1") == 1
    assert leg_remaining(order, "leg2") == 2
    assert paid_legs(order) == ["leg1"]
    assert not all_legs_fulfilled(order)

    # 日历/提醒只包含已付款的第1程
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert resolve_trip_dates(session, order) == [{"date": "2027-02-14", "label": "第1程"}]
        bookings = collect_bookings(session, order)
        assert len(bookings) == 1 and bookings[0]["label"] == "第1程"
        ics = build_order_ics(order, [], bookings=bookings)
        assert ics.count("BEGIN:VEVENT") == 1 and "去程" not in ics

    # 支付第二程（2 张）→ 全部程完成，整单成交
    card2_id = _trigger_card(
        session_factory,
        order_id,
        event_id="evt-leg2-pay",
        payload=_real_payload("MU2002", "成都-西安", "2027-02-18", 580, seats=2, leg="leg2"),
    )
    with session_factory.begin() as session:
        session.get(DecisionCard, card2_id).quantity = 2
    executor.confirm_card(card2_id)
    order, done = executor.confirm_payment(order_id)
    assert done is True
    assert order.status is OrderStatus.EXECUTED
    assert all_legs_fulfilled(order)
    assert paid_legs(order) == ["leg1", "leg2"]
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        bookings = collect_bookings(session, order)
        assert [b["label"] for b in bookings] == ["第1程", "第2程"]
        ics = build_order_ics(order, [], bookings=bookings)
        assert ics.count("BEGIN:VEVENT") == 2
        assert "第1程" in ics and "第2程" in ics


# ---------- 往返灵活日期窗口 ----------


def test_roundtrip_window_poller_queries_all_dates_for_both_legs(session_factory, bus):
    order_id = _create_flight_order(
        session_factory,
        conditions={
            "route": "福州-成都",
            "round_trip": "1",
            "date_start": "2027-02-14",
            "date_end": "2027-02-16",
            "back_route": "成都-福州",
            "back_date_start": "2027-02-20",
            "back_date_end": "2027-02-21",
            "live_only": "true",
        },
        quantity=1,
        budget_max=1200,
        target="福州-成都 往返",
    )
    MonitorEngine(session_factory, bus)
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("OUT14", 900)],
            ("福州", "成都", "2027-02-15"): [_flight("OUT15", 800)],
            ("福州", "成都", "2027-02-16"): [_flight("OUT16", 850)],
            ("成都", "福州", "2027-02-20"): [_flight("BACK20", 700)],
            ("成都", "福州", "2027-02-21"): [_flight("BACK21", 650)],
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)
    stats = poller.poll_once()
    assert stats["queries"] == 5
    assert stats["events"] == 1
    with session_factory.begin() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert "去程" in card.title and "2月15日" in card.title
        assert card.price == 800
        session.get(DecisionCard, card.id).status = CardStatus.REJECTED
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING

    # 去程被拒后下一轮回程命中窗口内最便宜的 2月21日
    poller.poll_once()
    assert poller.poll_once()  # 再跑一轮保证幂等无新卡
    with session_factory() as session:
        card = session.scalars(select(DecisionCard).order_by(DecisionCard.id.desc())).first()
        assert "回程" in card.title and "2月21日" in card.title
        assert card.price == 650
        assert trip_legs(session.get(DelegationOrder, order_id)) == ["out", "back"]


# ---------- 行李额 / 退改签约束 ----------


def test_parser_parses_baggage_and_refund_flags():
    item = {
        "journeys": [
            {
                "journeyType": "直达",
                "totalDuration": "180",
                "segments": [
                    {
                        "depCityName": "福州", "arrCityName": "成都",
                        "depDateTime": "2027-02-14 09:00:00",
                        "marketingTransportName": "东航", "marketingTransportNo": "MU5108",
                        "quantity": "5", "seatClassName": "经济舱",
                        "baggage": "20KG",
                    }
                ],
            }
        ],
        "jumpUrl": "https://router.feizhu.com/mu5108",
        "ticketPrice": "700",
        "refundable": True,
        "changeable": False,
    }
    parsed = FlyAISource._parse_item(item, "2027-02-14")
    assert parsed is not None
    assert parsed["baggage_kg"] == 20
    assert parsed["refundable"] is True and parsed["changeable"] is False


def test_poller_filters_by_baggage_and_refund_constraints(session_factory, bus):
    order_id = _create_flight_order(
        session_factory,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "min_checked_baggage_kg": "20",
            "refundable": "true",
            "changeable": "true",
        },
        quantity=1,
        budget_max=2000,
    )
    MonitorEngine(session_factory, bus, card_generator=CardGenerator())
    cheap = _flight("CHEAP1", 500)
    cheap.update({"baggage_kg": 0, "refundable": True, "changeable": True})
    unknown = _flight("UNKNOWN1", 550)
    unknown.update({"baggage_kg": None, "refundable": True, "changeable": True})
    no_refund = _flight("NOREF1", 600)
    no_refund.update({"baggage_kg": 20, "refundable": False, "changeable": True})
    ok_flight = _flight("GOOD1", 700)
    ok_flight.update({"baggage_kg": 20, "refundable": True, "changeable": True})
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [cheap, unknown, no_refund, ok_flight]})
    poller = RealFlightPoller(session_factory, bus, source)
    stats = poller.poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "GOOD1"
        assert payload["baggage_kg"] == 20
        assert payload["refundable"] is True
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.TRIGGERED


def test_history_trend_filters_baggage_and_refund_constraints(session_factory):
    from app.models import FlightOfferSnapshot

    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            conditions={
                "route": "福州-成都",
                "date": "2027-02-14",
                "min_checked_baggage_kg": "20",
                "refundable": "true",
            },
        )
        session.add(order)
        session.flush()
        order_id = order.id
    base = now_utc() - timedelta(days=2)
    with session_factory.begin() as session:
        session.add_all(
            [
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-14", flight_no="BAD1", price=400,
                    seats=5, price_basis="final", observed_at=base, baggage_kg=0,
                    refundable=True, changeable=True,
                ),
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-14", flight_no="GOOD1", price=800,
                    seats=5, price_basis="final", observed_at=base, baggage_kg=20,
                    refundable=True, changeable=True,
                ),
            ]
        )
    with session_factory() as session:
        trend = build_price_trend(session, session.get(DelegationOrder, order_id), days=7)
        assert [p["min_price"] for p in trend["points"]] == [800]
        assert trend["low"] == 800
    forecast = PriceForecastService(session_factory, price_basis="final", now_fn=now_utc).build_forecast(order_id)
    assert forecast["current_price"] == 800


def test_validation_and_edit_support_baggage_refund_conditions(session_factory):
    orders = OrderService(session_factory)
    from app.engines.order_parser import ParsedOrderSpec

    spec = ParsedOrderSpec(
        target="福州-成都",
        category=OrderCategory.FLIGHT,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
        quantity=1,
        budget_max=900,
    )
    order = orders.create_from_spec(spec, user_id="u_a")
    orders.activate(order.id)
    updated, changes = orders.update_order(
        order.id,
        {"min_checked_baggage_kg": "20", "refundable": "true", "changeable": "true"},
        text="改条件",
        parse_mode="structured",
    )
    assert updated.conditions["min_checked_baggage_kg"] == "20"
    assert "min_checked_baggage_kg" in changes

    with pytest.raises(ValueError):
        from app.services.order_validation import validate_flight_conditions

        validate_flight_conditions(
            {"route": "福州-成都", "date": "2027-02-14", "min_checked_baggage_kg": "99"}
        )
