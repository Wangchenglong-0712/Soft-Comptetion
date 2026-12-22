"""国际/港澳台航线建模测试：区域标记、证件/时区提示、跨境税费与乘客票价。"""

from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.card_generator import CardGenerator
from app.engines.monitor_engine import MonitorEngine
from app.engines.rule_engine import RuleEngine
from app.enums import OrderCategory, OrderStatus
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.services.city_adcode import city_adcode
from app.services.clock import now_utc
from app.services.flight_fees import (
    FlightFeeRule,
    city_coordinates,
    city_info,
    compute_flight_fees,
    compute_passenger_fares,
    passenger_fares_from_event,
    route_region,
    travel_advice,
)
from app.services.real_flight import FlyAISource, RealFlightPoller
from app.services.reminder_assistant import build_reminder_specs

from factories import make_order
from test_real_flight import FakeFlyAISource, _watching_order_id


def _flight(flight_no: str, price: int, **extra) -> dict:
    base = {
        "flight_no": flight_no,
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "10:00",
        "date": "",
        "price": price,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 180,
        "dep_airport": "福州长乐",
        "arr_airport": "东京成田",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
    }
    base.update(extra)
    return base


# ---------- 城市元数据 / 区域 / 证件时区提示 ----------


def test_city_metadata_expands_international_and_region_detection():
    for city, region, tz in (
        ("香港", "hongkong", 8),
        ("澳门", "macau", 8),
        ("台北", "taiwan", 8),
        ("东京", "international", 9),
        ("首尔", "international", 9),
        ("新加坡", "international", 8),
        ("伦敦", "international", 0),
        ("纽约", "international", -5),
    ):
        info = city_info(city)
        assert info is not None
        assert info["region"] == region and info["tz"] == tz
        assert city_coordinates(city) is not None
    assert city_info("东京成田")["name"] == "东京"
    assert city_info("福州")["region"] == "mainland"
    assert city_info("不存在的城市") is None
    # 高德 adcode 不覆盖国际城市（天气增强自动降级跳过）
    assert city_adcode("东京") is None and city_adcode("香港") == "810000"

    assert route_region("福州-成都") == "domestic"
    assert route_region("上海-香港") == "hongkong_macau"
    assert route_region("厦门-台北") == "taiwan"
    assert route_region("福州-东京") == "international"
    assert route_region("香港-东京") == "international"


def test_travel_advice_documents_and_timezone_hints():
    assert travel_advice("福州-成都") == []
    jp = travel_advice("福州-东京")
    joined = " ".join(jp)
    assert "护照" in joined and "日本签证" in joined
    assert "快 1 小时" in joined
    assert "提前约 3 小时" in joined
    hk = " ".join(travel_advice("上海-香港"))
    assert "港澳通行证" in hk and "同一时区" in hk
    tw = " ".join(travel_advice("厦门-台北"))
    assert "台湾通行证" in tw
    us = " ".join(travel_advice("北京-纽约"))
    assert "慢 13 小时" in us and "美国签证" in us


# ---------- 国际/港澳台税费估算 ----------


def test_international_fees_airport_fuel_tax_and_passengers():
    # 福州-东京 长航段：机建 90 + 国际燃油 700 + 境外税费 120
    fees = compute_flight_fees(1000, [("福州", "东京")])
    assert (fees.airport_fee, fees.fuel_surcharge, fees.tax) == (90, 700, 120)
    assert fees.fees_total == 910 and fees.final_price == 1910

    # 福州-香港 短航段：国际燃油短程 250
    hk_fees = compute_flight_fees(800, [("福州", "香港")])
    assert (hk_fees.airport_fee, hk_fees.fuel_surcharge, hk_fees.tax) == (90, 250, 120)
    assert hk_fees.final_price == 800 + 460

    # 国内段 + 国际段混合中转：按航段分别计算
    mixed = compute_flight_fees(1000, [("福州", "上海"), ("上海", "东京")])
    assert mixed.airport_fee == 50 + 90
    assert mixed.fuel_surcharge == 80 + 700  # 福州-上海 80；上海-东京 700
    assert mixed.tax == 120

    # 关闭含税估算：只留票面价
    off = compute_flight_fees(1000, [("福州", "东京")], FlightFeeRule(include_fees=False))
    assert off.final_price == 1000 and off.tax == 0

    # 儿童/婴儿国际票价因子：儿童票面 75%、机建/燃油/税同为 100%；婴儿票面 10%、其余 0
    breakdown = compute_passenger_fares(
        1000, [("福州", "东京")], adults=2, children=1, infants=1
    )
    assert breakdown["cross_border"] is True
    lines = {line["type"]: line for line in breakdown["lines"]}
    assert lines["adult"]["unit_final_price"] == 1910
    assert lines["child"]["unit_ticket_price"] == 750
    assert lines["child"]["unit_airport_fee"] == 90
    assert lines["child"]["unit_fuel_surcharge"] == 700
    assert lines["child"]["unit_tax"] == 120
    assert lines["child"]["unit_final_price"] == 1660
    assert lines["infant"]["unit_ticket_price"] == 100
    assert lines["infant"]["unit_final_price"] == 100
    assert breakdown["total_tax"] == 120 * 3
    assert breakdown["total_price"] == 2 * 1910 + 1660 + 100 == 5580

    # 自定义国际票价因子
    custom = FlightFeeRule(international_child_ticket_factor=0.8, international_infant_ticket_factor=0.2)
    custom_b = compute_passenger_fares(
        1000, [("福州", "东京")], custom, adults=1, children=1, infants=1
    )
    custom_lines = {line["type"]: line for line in custom_b["lines"]}
    assert custom_lines["child"]["unit_ticket_price"] == 800
    assert custom_lines["infant"]["unit_ticket_price"] == 200

    # 从事件 payload 估算（按 route 判断跨境）
    payload_b = passenger_fares_from_event(
        {
            "route": "福州-东京",
            "price": 1910,
            "ticket_price": 1000,
            "airport_fee": 90,
            "fuel_surcharge": 700,
            "tax": 120,
        },
        adults=2,
        children=1,
        infants=1,
    )
    assert payload_b["total_price"] == 5580


def test_flyai_parse_international_fee_fields():
    item = {
        "journeys": [
            {
                "journeyType": "直达",
                "totalDuration": "180",
                "segments": [
                    {
                        "depCityName": "福州", "arrCityName": "东京",
                        "depDateTime": "2027-02-14 09:00:00",
                        "marketingTransportName": "东航", "marketingTransportNo": "MU535",
                        "quantity": "5", "seatClassName": "经济舱",
                    }
                ],
            }
        ],
        "jumpUrl": "https://router.feizhu.com/mu535",
        "ticketPrice": "1000",
    }
    parsed = FlyAISource._parse_item(item, "2027-02-14")
    assert parsed is not None
    assert (parsed["airport_fee"], parsed["fuel_surcharge"], parsed["tax"]) == (90, 700, 120)
    assert parsed["price"] == 1910


# ---------- 校验：放开港澳台/国际并标记区域 ----------


def test_api_accepts_international_and_regional_routes_with_region_tag(client):
    base = {
        "target": "测试",
        "category": "flight",
        "conditions": {},
        "quantity": 1,
        "budget_max": 5000,
        "user_id": "u_demo",
    }
    cases = [
        ("福州-东京", "international"),
        ("上海-香港", "hongkong_macau"),
        ("厦门-台北", "taiwan"),
        ("福州-成都", "domestic"),
    ]
    for index, (route, expected) in enumerate(cases):
        resp = client.post(
            "/api/orders",
            json={
                **base,
                "target": route,
                "user_id": f"u_intl_{index}",
                "conditions": {"route": route, "date": "2027-02-14"},
            },
        )
        assert resp.status_code == 200, (route, resp.text)
        assert resp.json()["order"]["conditions"]["route_region"] == expected

    multi = client.post(
        "/api/orders",
        json={
            **base,
            "target": "多程 福州-香港-东京",
            "user_id": "u_intl_multi",
            "conditions": {
                "legs": [
                    {"route": "福州-香港", "date": "2027-02-14"},
                    {"route": "香港-东京", "date": "2027-02-18"},
                ]
            },
        },
    )
    assert multi.status_code == 200, multi.text
    cond = multi.json()["order"]["conditions"]
    assert cond["route_region"] == "international"
    assert [leg["region"] for leg in cond["legs"]] == ["hongkong_macau", "international"]


# ---------- 巡检 / 规则 / 卡片 / 提醒闭环 ----------


def test_international_poller_card_rule_and_reminder_hints(session_factory, bus):
    order_id = _watching_order_id(
        session_factory,
        budget=5000,
        quantity=1,
        conditions={
            "route": "福州-东京",
            "date": "2027-02-14",
            "live_only": "true",
            "route_region": "international",
        },
        target="福州-东京",
    )
    MonitorEngine(session_factory, bus, card_generator=CardGenerator())
    flight = _flight(
        "MU535",
        1910,
        ticket_price=1000,
        airport_fee=90,
        fuel_surcharge=700,
        tax=120,
    )
    source = FakeFlyAISource({("福州", "东京", "2027-02-14"): [flight]})
    stats = RealFlightPoller(session_factory, bus, source).poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        event = session.scalars(select(MonitorEvent)).one()
        assert event.payload["route"] == "福州-东京"
        assert event.payload["tax"] == 120
        card = session.scalars(select(DecisionCard)).one()
        assert card.price == 1910
        assert card.tax == 120
        reasons = " ".join(card.reasons)
        assert "护照" in reasons and "日本签证" in reasons
        assert "快 1 小时" in reasons
        assert "提前约 3 小时" in reasons

    # 出行提醒助手：跨境/国际清单补充证件签注/时区与转换插头
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        keys = {s["item_key"] for s in build_reminder_specs(order)}
        assert {"cross_border_docs", "travel_adapter_currency"} <= keys
    domestic = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都",
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    domestic_keys = {s["item_key"] for s in build_reminder_specs(domestic)}
    assert "cross_border_docs" not in domestic_keys and "travel_adapter_currency" not in domestic_keys
