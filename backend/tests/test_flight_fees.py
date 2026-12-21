"""真实机票含税价测试：费用估算规则、解析/巡检接入、预算比较、含税明细展示与历史口径过滤。"""

from __future__ import annotations

import json
import math
import subprocess
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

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
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    MonitorEvent,
)
from app.services.clock import now_utc
from app.services.flight_fees import (
    FlightFeeRule,
    city_coordinates,
    compute_flight_fees,
    segment_distance_km,
)
from app.services.price_trend import build_price_trend
from app.services.real_flight import FlyAISource, RealFlightPoller
from app.services.wait_insight import WaitInsightService
from app.services.webhook import build_card_message


# ---------- 费用规则（纯函数） ----------


def test_compute_flight_fees_short_long_unknown_and_connecting():
    # 福州→上海 ~611km（≤800）：机场建设费 50 + 燃油附加费 80
    short = compute_flight_fees(500, [("福州", "上海")])
    assert (short.ticket_price, short.airport_fee, short.fuel_surcharge) == (500, 50, 80)
    assert short.fees_total == 130 and short.final_price == 630

    # 福州→成都 ~1571km（>800）：50 + 150
    long_haul = compute_flight_fees(500, [("福州", "成都")])
    assert (long_haul.airport_fee, long_haul.fuel_surcharge, long_haul.final_price) == (50, 150, 700)

    # 未知城市：保守按长航线估算，且不低估
    unknown = compute_flight_fees(500, [("未知小城", "成都")])
    assert (unknown.airport_fee, unknown.fuel_surcharge, unknown.final_price) == (50, 150, 700)

    # 没有任何航段信息：按 1 段长航线兜底
    fallback = compute_flight_fees(500, [])
    assert (fallback.airport_fee, fallback.fuel_surcharge, fallback.final_price) == (50, 150, 700)

    # 中转两段逐段累加：福州→广州(~692km: 50+80) + 广州→成都(~1231km: 50+150)
    transfer = compute_flight_fees(380, [("福州", "广州"), ("广州", "成都")])
    assert (transfer.airport_fee, transfer.fuel_surcharge, transfer.final_price) == (100, 230, 710)

    # 关闭含税开关：退化为票面价
    off = compute_flight_fees(500, [("福州", "成都")], FlightFeeRule(include_fees=False))
    assert (off.airport_fee, off.fuel_surcharge, off.final_price) == (0, 0, 500)


def test_compute_flight_fees_threshold_is_inclusive():
    distance = segment_distance_km("福州", "上海")
    assert distance is not None and 600 < distance < 620
    inclusive = FlightFeeRule(distance_threshold_km=int(math.ceil(distance)))
    assert compute_flight_fees(500, [("福州", "上海")], inclusive).fuel_surcharge == 80
    below = FlightFeeRule(distance_threshold_km=int(math.ceil(distance)) - 1)
    assert compute_flight_fees(500, [("福州", "上海")], below).fuel_surcharge == 150
    # 自定义费率：按配置计算，不写死 50/80/150
    custom = FlightFeeRule(airport_fee=40, fuel_short=60, fuel_long=120)
    fees = compute_flight_fees(800, [("福州", "成都")], custom)
    assert (fees.airport_fee, fees.fuel_surcharge, fees.final_price) == (40, 120, 960)


def test_city_coordinates_tolerates_suffixes():
    assert city_coordinates("成都天府") == city_coordinates("成都")
    assert city_coordinates("福州长乐国际机场") == city_coordinates("福州")
    assert city_coordinates("长乐国际机场") is None  # 仅机场名且不以城市名开头：视为未知
    assert city_coordinates("") is None and city_coordinates(None) is None


# ---------- FlyAI 解析接入 ----------


def _flyai_item(
    ticket: str = "800.00",
    *,
    journey_type: str = "直达",
    segments: list[dict] | None = None,
    flight_no: str = "MU5108",
    airline: str = "东航",
    depart: str = "2027-02-14 20:05:00",
    quantity: str = "5",
) -> dict:
    if segments is None:
        segments = [
            {
                "depCityName": "福州",
                "arrCityName": "成都",
                "depDateTime": depart,
                "marketingTransportName": airline,
                "marketingTransportNo": flight_no,
                "quantity": quantity,
                "seatClassName": "经济舱",
            }
        ]
    return {
        "journeys": [{"journeyType": journey_type, "totalDuration": "190", "segments": segments}],
        "jumpUrl": "https://router.feizhu.com/multi/webview?url=sample",
        "ticketPrice": ticket,
    }


def _flyai_payload(items: list[dict]) -> str:
    return json.dumps(
        {"status": 0, "message": "success", "data": {"itemList": items}}, ensure_ascii=False
    )


def test_parse_item_fee_inclusive_and_station_only_fallback():
    parsed = FlyAISource._parse_item(_flyai_item("800.00"), "2027-02-14")
    assert parsed is not None
    # 福州→成都 >800km：800 + 50 + 150 = 1000
    assert parsed["price"] == 1000
    assert parsed["ticket_price"] == 800
    assert parsed["airport_fee"] == 50
    assert parsed["fuel_surcharge"] == 150

    # 只有机场名（无法识别城市）→ 按长航线保守估算
    station_only = _flyai_item(
        "700.00",
        segments=[
            {
                "depStationName": "长乐国际机场",
                "arrStationName": "天府机场",
                "depDateTime": "2027-02-14 20:05:00",
                "marketingTransportName": "东航",
                "marketingTransportNo": "MU5108",
                "quantity": "5",
                "seatClassName": "经济舱",
            }
        ],
    )
    fallback = FlyAISource._parse_item(station_only, "2027-02-14")
    assert fallback is not None
    assert (fallback["airport_fee"], fallback["fuel_surcharge"], fallback["price"]) == (50, 150, 900)


def test_parse_item_without_fees_keeps_ticket_price():
    rule = FlightFeeRule(include_fees=False)
    parsed = FlyAISource._parse_item(_flyai_item("800.00"), "2027-02-14", rule)
    assert parsed is not None
    assert parsed["price"] == 800
    assert parsed["ticket_price"] is None
    assert parsed["airport_fee"] is None
    assert parsed["fuel_surcharge"] is None


# ---------- 巡检 / 预算 / 决策卡 / 快照 ----------


class _EmptySource:
    def search_flights(self, origin, dest, date):  # pragma: no cover - 不会被调用
        return []


def _watching_order_id(session_factory, *, budget: int | None = 1000) -> int:
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id="u_demo",
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=budget,
            valid_until=now_utc() + timedelta(days=3),
            status=OrderStatus.WATCHING,
        )
        session.add(order)
        session.flush()
        return order.id


def _patch_cli(monkeypatch, payload_text: str) -> None:
    from app.services import real_flight

    monkeypatch.setattr(
        real_flight.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, payload_text, ""),
    )


def test_poll_budget_uses_fee_inclusive_price_and_persists_breakdown(
    session_factory, bus, monkeypatch
):
    """预算按含税估算价比较；命中后事件/决策卡/快照都带含税明细与 price_basis=final。"""
    _patch_cli(monkeypatch, _flyai_payload([_flyai_item("800.00")]))
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=950)  # 票面 800 在预算内，含税 1000 超预算
    poller = RealFlightPoller(session_factory, bus, FlyAISource("flyai"))

    stats = poller.poll_once()
    assert stats["queries"] == 1 and stats["events"] == 0
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []

    # 预算调到含税价 1000 → 命中
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).budget_max = 1000
    stats = poller.poll_once()
    assert stats["events"] == 1

    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.TRIGGERED
        assert order.last_notified_price == 1000  # 防重价也是含税口径

        card = session.scalars(select(DecisionCard)).one()
        assert (card.price, card.quantity) == (1000, 1)
        assert (card.ticket_price, card.airport_fee, card.fuel_surcharge) == (800, 50, 150)
        assert card.status is CardStatus.PENDING
        out = card_out(card, order_target="福州-成都")
        assert out["price"] == 1000
        assert out["ticket_price"] == 800
        assert out["airport_fee"] == 50
        assert out["fuel_surcharge"] == 150

        event_row = session.scalars(select(MonitorEvent)).one()
        payload = event_row.payload
        assert payload["price"] == 1000
        assert payload["ticket_price"] == 800
        assert payload["airport_fee"] == 50
        assert payload["fuel_surcharge"] == 150

        # 两轮巡检各写一份快照/报价明细（第一轮未命中但已留档），口径与价格一致
        snaps = session.scalars(select(FlightPriceSnapshot)).all()
        assert len(snaps) == 2
        assert all(s.min_price == 1000 and s.price_basis == "final" for s in snaps)
        offers = session.scalars(select(FlightOfferSnapshot)).all()
        assert len(offers) == 2
        assert all(o.price == 1000 and o.price_basis == "final" for o in offers)


def test_poll_without_fees_marks_snapshots_as_ticket_basis(session_factory, bus, monkeypatch):
    _patch_cli(monkeypatch, _flyai_payload([_flyai_item("800.00")]))
    MonitorEngine(session_factory, bus)
    _watching_order_id(session_factory, budget=800)
    rule = FlightFeeRule(include_fees=False)
    poller = RealFlightPoller(
        session_factory, bus, FlyAISource("flyai", fee_rule=rule), price_basis="ticket"
    )

    stats = poller.poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.price == 800
        assert card.ticket_price is None and card.airport_fee is None
        assert card_out(card)["ticket_price"] is None
        snap = session.scalars(select(FlightPriceSnapshot)).one()
        assert snap.min_price == 800 and snap.price_basis == "ticket"
        offer = session.scalars(select(FlightOfferSnapshot)).one()
        assert offer.price_basis == "ticket"
        event_row = session.scalars(select(MonitorEvent)).one()
        assert "ticket_price" not in event_row.payload


def test_card_confirm_locks_fee_inclusive_total(session_factory, bus, monkeypatch):
    """确认后待付款总额按含税估算价 × 数量锁定（2 张共 2000）。"""
    from app.engines.executor import Executor
    from app.enums import ReceiptAction
    from app.mock import MockFlightService, MockRestaurantService, MockTicketService
    from app.models import Receipt

    _patch_cli(monkeypatch, _flyai_payload([_flyai_item("800.00")]))
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=1000)
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).quantity = 2
    poller = RealFlightPoller(session_factory, bus, FlyAISource("flyai"))
    assert poller.poll_once()["events"] == 1

    executor = Executor(
        session_factory,
        {
            OrderCategory.TICKET: MockTicketService(session_factory, bus),
            OrderCategory.RESTAURANT: MockRestaurantService(session_factory, bus),
            OrderCategory.FLIGHT: MockFlightService(session_factory, bus),
        },
    )
    with session_factory() as session:
        card_id = session.scalars(select(DecisionCard)).one().id
    card, order, booking = executor.confirm_card(card_id)
    assert booking["mode"] == "booking_link"
    assert booking["unit_price"] == 1000 and booking["total_price"] == 2000
    assert order.payment_total == 2000 and order.payment_quantity == 2
    with session_factory() as session:
        locked = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.PRICE_LOCKED)
        ).one()
        assert locked.detail["price"] == 1000 and locked.detail["total_price"] == 2000


# ---------- Webhook 文案 ----------


def test_webhook_card_message_contains_fee_breakdown_only_when_present():
    order = SimpleNamespace(id=7, user_id="u_demo")
    deadline = datetime(2027, 2, 14, 12, 30, 0)
    card = SimpleNamespace(
        id=9,
        title="福州-成都：降价出现！",
        price=1000,
        quantity=2,
        deadline_at=deadline,
        reasons=["¥1000，正好卡在你的预算内"],
        ticket_price=800,
        airport_fee=50,
        fuel_surcharge=150,
    )
    msg = build_card_message(order, card)
    content = msg["text"]["content"]
    assert "含税估算 ¥1000 × 2 张，共 ¥2000" in content
    assert "票面价 ¥800 + 机场建设费 ¥50 + 燃油附加费 ¥150/人" in content
    assert msg["wingwatch"]["price"] == 1000
    assert msg["wingwatch"]["ticket_price"] == 800
    assert msg["wingwatch"]["airport_fee"] == 50
    assert msg["wingwatch"]["fuel_surcharge"] == 150

    plain = build_card_message(order, SimpleNamespace(**{**card.__dict__, "ticket_price": None}))
    assert "¥1000 × 2 张，共 ¥2000" in plain["text"]["content"]
    assert "含税" not in plain["text"]["content"]
    assert "ticket_price" not in plain["wingwatch"]


# ---------- 历史口径：旧票面价数据不混入含税分析 ----------


def test_legacy_ticket_basis_rows_are_excluded_from_trend_lows_and_insight(session_factory, bus):
    now = now_utc()
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id="u_demo",
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=800,
            valid_until=now + timedelta(days=3),
            status=OrderStatus.WATCHING,
        )
        session.add(order)
        session.add_all(
            [
                # 旧数据（票面价口径）：不应参与含税走势/近 7 天最低/等待洞察
                FlightPriceSnapshot(
                    route="福州-成都", date="2027-02-14", min_price=500, flight_no="OLD1",
                    price_basis="ticket", checked_at=now - timedelta(hours=3),
                ),
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-14", flight_no="OLD2", airline="国航",
                    journey_type="直达", depart_time="21:00", cabin_class="经济舱", seats=3,
                    price=480, price_basis="ticket", source="real",
                    observed_at=now - timedelta(hours=3),
                ),
                # 新数据（含税估算口径）
                FlightPriceSnapshot(
                    route="福州-成都", date="2027-02-14", min_price=720, flight_no="NEW1",
                    price_basis="final", checked_at=now - timedelta(hours=1),
                ),
                FlightOfferSnapshot(
                    route="福州-成都", date="2027-02-14", flight_no="NEW1", airline="东航",
                    journey_type="直达", depart_time="20:00", cabin_class="经济舱", seats=3,
                    price=720, price_basis="final", source="real",
                    observed_at=now - timedelta(hours=1),
                ),
                # 旧版真实事件（只有票面价，无 ticket_price 字段）→ 含税口径下跳过
                MonitorEvent(
                    event_id="evt-real-legacy", source=EventSource.FLIGHT,
                    channel=EventChannel.OFFICIAL, type=EventType.PRICE_DROP,
                    payload={
                        "route": "福州-成都", "date": "2027-02-14", "price": 450,
                        "flight_no": "OLD3", "seats": 2, "source_type": "real",
                    },
                    occurred_at=now - timedelta(hours=3),
                ),
                # Mock/演示事件无税费概念 → 保留
                MonitorEvent(
                    event_id="evt-mock-demo", source=EventSource.FLIGHT,
                    channel=EventChannel.OFFICIAL, type=EventType.PRICE_DROP,
                    payload={
                        "route": "福州-成都", "date": "2027-02-14", "price": 760,
                        "flight_no": "MOCK1", "seats": 2,
                    },
                    occurred_at=now - timedelta(hours=2),
                ),
            ]
        )
        session.flush()
        order_id = order.id

    # 走势：只画含税口径
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        trend = build_price_trend(session, order, days=7)
        assert [p["min_price"] for p in trend["points"]] == [720]
        assert trend["low"] == 720 and trend["latest"] == 720

    # 近 7 天最低：忽略 ticket 行（500）
    poller = RealFlightPoller(session_factory, bus, _EmptySource())
    lows = poller._history_lows([("福州-成都", "2027-02-14")], now)
    assert lows[("福州-成都", "2027-02-14")] == 720

    # 等待洞察：默认 final 口径 → NEW1 + MOCK1；ticket 口径 → 历史票面价数据
    final_report = WaitInsightService(session_factory, None).build_report(
        order_id, trigger="manual", persist=False
    )
    assert final_report["history"]["candidate_count"] == 2
    ticket_report = WaitInsightService(session_factory, None, price_basis="ticket").build_report(
        order_id, trigger="manual", persist=False
    )
    assert ticket_report["history"]["candidate_count"] == 4


# ---------- 配置默认值与校验 ----------


def test_fee_settings_defaults_and_bounds():
    settings = Settings(_env_file=None)
    assert settings.flight_fare_include_fees is True
    assert settings.flight_airport_fee == 50
    assert settings.flight_fuel_surcharge_short == 80
    assert settings.flight_fuel_surcharge_long == 150
    assert settings.flight_fuel_distance_threshold_km == 800
    with pytest.raises(ValidationError):
        Settings(_env_file=None, flight_airport_fee=-1)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, flight_fuel_distance_threshold_km=0)
