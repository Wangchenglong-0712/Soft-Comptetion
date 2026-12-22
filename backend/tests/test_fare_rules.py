"""退改签规则测试：票价档位、时间阶梯手续费、改签成本与决策卡/提醒展示。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.api.serialize import card_out
from app.engines.card_generator import CardGenerator
from app.engines.monitor_engine import MonitorEngine
from app.enums import CardStatus, EventChannel, EventSource, EventType, OrderCategory, OrderStatus
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.clock import now_utc
from app.services.fare_rules import build_fare_policy, infer_fare_tier
from app.services.real_flight import RealFlightPoller
from app.services.reminder_assistant import ReminderAssistant, build_reminder_specs

from factories import make_order
from test_real_flight import FakeFlyAISource, _watching_order_id


def _payload(**overrides) -> dict:
    base = {
        "route": "福州-成都",
        "date": "2027-02-20",
        "depart_time": "10:00",
        "ticket_price": 700,
        "airport_fee": 50,
        "fuel_surcharge": 150,
        "price": 900,
        "cabin_class": "经济舱",
        "fare_tier": "economy_standard",
        "refundable": True,
        "changeable": True,
    }
    base.update(overrides)
    return base


DEPART = datetime(2027, 2, 20, 10, 0)


def test_fare_tier_inference_from_cabin_basis_and_flags():
    assert infer_fare_tier({"cabin_class": "经济舱"}) == "economy_standard"
    assert infer_fare_tier({"cabin_class": "经济舱", "fare_basis": "Y"}) == "economy_full"
    assert infer_fare_tier({"cabin_class": "商务舱"}) == "business_flex"
    assert infer_fare_tier({"cabin_class": "头等舱"}) == "first_flex"
    assert infer_fare_tier({"cabin_class": "经济舱", "refundable": False}) == "basic"
    assert infer_fare_tier({"cabin_class": "经济舱", "changeable": False}) == "basic"
    # 显式 fare_tier 优先
    assert infer_fare_tier({"cabin_class": "经济舱", "fare_tier": "economy_discount", "refundable": False}) == "economy_discount"


def test_economy_standard_ladder_fees_vary_with_hours_before_departure():
    p = _payload()
    cases = [
        # (now, refund_rate, refund_fee, refund_amount, change_rate, change_fee)
        (DEPART - timedelta(hours=168), 0.10, 70, 830, 0.05, 35),
        (DEPART - timedelta(hours=120), 0.20, 140, 760, 0.10, 70),
        (DEPART - timedelta(hours=22), 0.50, 350, 550, 0.20, 140),
        (DEPART - timedelta(hours=1), 0.70, 490, 410, 0.30, 210),
        (DEPART + timedelta(hours=2), 0.70, 490, 410, 0.30, 210),
    ]
    for now, r_rate, r_fee, r_refund, c_rate, c_fee in cases:
        policy = build_fare_policy(p, now_local=now)
        assert policy["fare_tier"] == "economy_standard"
        assert policy["ticket_price_base"] == 700 and policy["total_paid"] == 900
        assert policy["refund"]["allowed"] is True
        assert policy["refund"]["rate"] == r_rate
        assert policy["refund"]["fee"] == r_fee
        assert policy["refund"]["refund_amount"] == r_refund
        assert policy["change"]["allowed"] is True
        assert policy["change"]["rate"] == c_rate
        assert policy["change"]["fee"] == c_fee
        assert policy["change"]["fare_diff"] is None and policy["change"]["fare_diff_estimated"] is False
        assert policy["change"]["total_cost"] == c_fee  # 新票价未知：只估算手续费
        assert policy["summary"].startswith("退改签估算（经济舱标准/折扣档，距起飞约")
        assert "实际以官方规则为准" in policy["summary"]


def test_discount_business_intl_and_change_fare_difference():
    now = DEPART - timedelta(hours=24)  # 24h 档位
    discount = build_fare_policy(
        _payload(fare_tier="economy_discount"), now_local=now, new_ticket_price=800
    )
    assert discount["fare_tier"] == "economy_discount"
    assert discount["refund"]["rate"] == 0.70 and discount["refund"]["fee"] == 490
    assert discount["change"]["rate"] == 0.50 and discount["change"]["fee"] == 350
    # 改签差价 = 新票价 800 - 票面 700 = 100；合计成本 350 + 100
    assert discount["change"]["fare_diff"] == 100
    assert discount["change"]["fare_diff_estimated"] is True
    assert discount["change"]["total_cost"] == 450

    business = build_fare_policy(
        _payload(
            cabin_class="商务舱",
            fare_tier=None,
            ticket_price=2000,
            airport_fee=90,
            fuel_surcharge=700,
            tax=120,
            price=2910,
        ),
        now_local=DEPART - timedelta(hours=100),
    )
    assert business["fare_tier"] == "business_flex"
    assert business["total_paid"] == 2910
    assert business["refund"]["rate"] == 0.10 and business["refund"]["fee"] == 200
    assert business["refund"]["refund_amount"] == 2710
    assert business["change"]["rate"] == 0.05 and business["change"]["fee"] == 100
    assert "商务舱（灵活）" in business["summary"]


def test_basic_and_explicit_non_refundable_have_no_refund_or_change_estimate():
    basic = build_fare_policy(_payload(fare_tier="basic"), now_local=DEPART - timedelta(hours=100))
    assert basic["refund"]["allowed"] is False and basic["refund"]["fee"] is None
    assert basic["refund"]["refund_amount"] == 0
    assert basic["change"]["allowed"] is False and basic["change"]["fee"] is None
    assert "不可退票" in basic["summary"] and "不可改签" in basic["summary"]

    # 档位可退但数据源明确 refundable/changeable=False：以数据源标记为准
    flagged = build_fare_policy(
        _payload(fare_tier="economy_full", refundable=False, changeable=False),
        now_local=DEPART - timedelta(hours=100),
    )
    assert flagged["refund"]["allowed"] is False and flagged["change"]["allowed"] is False


def test_api_validates_fare_tier_condition(client):
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 900,
    }
    ok = client.post(
        "/api/orders",
        json={
            **base,
            "user_id": "u_tier_ok",
            "conditions": {**base["conditions"], "fare_tier": "economy_full"},
        },
    )
    assert ok.status_code == 200, ok.text
    assert ok.json()["order"]["conditions"]["fare_tier"] == "economy_full"
    bad = client.post(
        "/api/orders",
        json={
            **base,
            "user_id": "u_tier_bad",
            "conditions": {**base["conditions"], "fare_tier": "vip_free"},
        },
    )
    assert bad.status_code == 422


def _fake_flight(flight_no: str, price: int, **extra) -> dict:
    base = {
        "flight_no": flight_no,
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "10:00",
        "date": "",
        "price": price,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 150,
        "dep_airport": "福州长乐",
        "arr_airport": "成都天府",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
        "ticket_price": 700,
        "airport_fee": 50,
        "fuel_surcharge": 150,
        "tax": 0,
        "refundable": True,
        "changeable": True,
        "fare_tier": "economy_discount",
    }
    base.update(extra)
    return base


def test_poller_filters_fare_tier_and_card_exposes_fare_policy(session_factory, bus):
    order_id = _watching_order_id(
        session_factory,
        budget=2000,
        quantity=1,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "fare_tier": "economy_full",
            "live_only": "true",
        },
    )
    MonitorEngine(session_factory, bus, card_generator=CardGenerator())
    standard = _fake_flight("MU1001", 500, fare_tier="economy_standard")
    full = _fake_flight("MU1002", 700, fare_tier="economy_full")
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [standard, full]})
    stats = RealFlightPoller(session_factory, bus, source).poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        event = session.scalars(select(MonitorEvent)).one()
        assert event.payload["fare_tier"] == "economy_full"
        card = session.scalars(select(DecisionCard)).one()
        assert card.title.startswith("福州-成都")
        policy = card.fare_policy
        assert policy["fare_tier"] == "economy_full"
        assert policy["refund"]["allowed"] is True
        assert policy["change"]["allowed"] is True
        assert policy["refund"]["rate"] == 0.05  # 远期档：全价经济舱退票 5%
        assert policy["refund"]["fee"] == 35  # 700 * 5%
        assert policy["change"]["rate"] == 0.0
        assert any("退改签估算" in r for r in card.reasons)
        serialized = card_out(card, order_target="福州-成都")
        assert serialized["fare_policy"] == policy


def test_poller_without_tier_condition_infers_tier_for_policy(session_factory, bus):
    _watching_order_id(
        session_factory,
        budget=2000,
        quantity=1,
        conditions={"route": "福州-成都", "date": "2027-02-14", "live_only": "true"},
    )
    MonitorEngine(session_factory, bus, card_generator=CardGenerator())
    flight = _fake_flight("MU2001", 900, fare_tier=None, fare_basis="Y")
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [flight]})
    RealFlightPoller(session_factory, bus, source).poll_once()
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.fare_policy["fare_tier"] == "economy_full"


def test_reminder_assistant_adds_fare_policy_checklist_item_from_confirmed_card(session_factory):
    class Recorder:
        def notify(self, order, card):
            pass

        def notify_blocked(self, order, event, violations):
            pass

        def notify_reminder(self, order, reminder):
            pass

    policy = build_fare_policy(
        _payload(fare_tier="economy_discount"),
        now_local=datetime(2027, 2, 10, 10, 0),
    )
    order = make_order(
        category=OrderCategory.FLIGHT,
        status=OrderStatus.EXECUTED,
        target="MU5108 福州-成都",
        conditions={"route": "福州-成都", "date": "2027-02-20"},
    )
    specs = {s["item_key"]: s for s in build_reminder_specs(order, None, fare_policy=policy)}
    assert "fare_policy" in specs
    assert "退票扣 30%" in specs["fare_policy"]["note"]
    assert "不可退改" not in specs["fare_policy"]["note"]

    with session_factory.begin() as session:
        row = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="MU5108 福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-20"},
        )
        session.add(row)
        session.flush()
        event = MonitorEvent(
            event_id="evt-fare-policy",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload=_payload(),
        )
        session.add(event)
        session.flush()
        session.add(
            DecisionCard(
                order_id=row.id,
                event_id=event.id,
                title="福州-成都：降价出现！",
                price=900,
                quantity=1,
                deadline_at=now_utc() + timedelta(minutes=15),
                status=CardStatus.CONFIRMED,
                fare_policy=policy,
            )
        )
        order_id = row.id

    assistant = ReminderAssistant(session_factory, Recorder())
    payload = assistant.get_reminder_payload(order_id)
    fare_items = [i for i in payload["items"] if i["item_key"] == "fare_policy"]
    assert len(fare_items) == 1
    assert "退改签规则提醒" in fare_items[0]["title"]
    assert "实际以官方规则为准" in fare_items[0]["note"]
