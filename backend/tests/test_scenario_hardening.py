"""场景补全回归测试：往返分程、时间守卫、免打扰复核、价格口径、日历/提醒、输入校验等。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text

from app.engines.card_generator import CardGenerator
from app.engines.executor import Executor
from app.engines.monitor_engine import MonitorEngine
from app.engines.order_parser import OrderParser
from app.engines.rule_engine import RuleEngine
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
from app.models import (
    DecisionCard,
    DeferredEvent,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    MonitorEvent,
    Receipt,
    TripReminderDispatch,
)
from app.services.calendar import build_order_ics
from app.services.city_adcode import city_adcode
from app.services.clock import now_utc, shanghai_now
from app.services.flight_fees import city_coordinates, compute_flight_fees
from app.services.itinerary import collect_bookings
from app.services.order_service import OrderEditError, OrderService
from app.services.real_flight import RealFlightPoller
from app.services.reminder_assistant import ReminderAssistant, resolve_trip_dates
from app.services.sweeper import Sweeper
from app.services.trip_legs import leg_remaining, paid_legs

from factories import make_order
from test_real_flight import FakeFlyAISource, _flight, _watching_order_id


def _rt_conditions(*, date="2027-02-14", back_date="2027-02-21") -> dict:
    return {
        "route": "福州-成都",
        "date": date,
        "round_trip": "1",
        "back_route": "成都-福州",
        "back_date": back_date,
    }


def _real_event(session, *, event_id: str, payload: dict) -> MonitorEvent:
    row = MonitorEvent(
        event_id=event_id,
        source=EventSource.FLIGHT,
        channel=EventChannel.OFFICIAL,
        type=EventType.PRICE_DROP,
        payload=payload,
    )
    session.add(row)
    session.flush()
    return row


def _confirm_leg(session_factory, executor: Executor, order_id: int, *, leg: str, date: str, price: int, flight_no: str):
    with session_factory.begin() as session:
        event = _real_event(
            session,
            event_id=f"evt-{order_id}-{leg}",
            payload={
                "flight_no": flight_no,
                "route": "福州-成都" if leg == "out" else "成都-福州",
                "date": date,
                "price": price,
                "seats": 2,
                "depart_time": "08:30" if leg == "out" else "19:45",
                "duration_min": 180,
                "booking_url": f"https://router.feizhu.com/{flight_no}",
                "source_type": "real",
                "leg": leg,
            },
        )
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title=f"福州-成都：降价出现！（{leg}）",
            price=price,
            quantity=1,
            deadline_at=now_utc() + timedelta(minutes=15),
        )
        session.add(card)
        session.flush()
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        card_id = card.id
    card, order, _ = executor.confirm_card(card_id)
    return card, order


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


# ---------- 往返分程 ----------


def test_roundtrip_pays_outbound_then_watches_return_then_executes(session_factory, bus, executor):
    order_id = _watching_order_id(
        session_factory,
        quantity=1,
        conditions=_rt_conditions(),
        target="福州-成都 往返",
    )
    _, order = _confirm_leg(
        session_factory, executor, order_id, leg="out", date="2027-02-14", price=800, flight_no="OUT001"
    )
    assert order.status is OrderStatus.AWAITING_PAYMENT
    assert order.payment_leg == "out"
    assert order.payment_deadline_at is not None

    order, done = executor.confirm_payment(order_id, external_order_no="FLIGGY-1")
    assert done is False
    assert order.status is OrderStatus.WATCHING
    assert order.leg_progress == {"out": 1, "back": 0}
    assert leg_remaining(order, "back") == 1
    assert paid_legs(order) == ["out"]

    # 回程仍在蹲守：下一轮巡检只查回程，并生成回程卡片
    MonitorEngine(session_factory, bus)
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("OUT001", 800)],
            ("成都", "福州", "2027-02-21"): [_flight("BACK01", 650)],
        }
    )
    from app.services.real_flight import RealFlightPoller

    poller = RealFlightPoller(session_factory, bus, source)
    stats = poller.poll_once()
    assert stats["queries"] == 1
    assert stats["events"] == 1
    with session_factory() as session:
        card = session.scalars(select(DecisionCard).order_by(DecisionCard.id.desc())).first()
        assert "回程" in card.title

    # 确认并支付回程 → 整单成交
    executor.confirm_card(card.id)
    order, done = executor.confirm_payment(order_id, external_order_no="FLIGGY-2")
    assert done is True
    assert order.status is OrderStatus.EXECUTED
    assert order.quantity == 0
    assert order.leg_progress == {"out": 1, "back": 1}
    assert paid_legs(order) == ["out", "back"]


def test_roundtrip_partial_payment_keeps_leg_progress_and_reminder_only_paid_leg(session_factory, bus, executor):
    order_id = _watching_order_id(
        session_factory,
        quantity=1,
        conditions=_rt_conditions(),
        target="福州-成都 往返",
    )
    _confirm_leg(
        session_factory, executor, order_id, leg="out", date="2027-02-14", price=800, flight_no="OUT001"
    )
    executor.confirm_payment(order_id)

    # 此时去程已付、回程未付：出行提醒只应包含去程，日历也只有一个事件
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.WATCHING
        assert resolve_trip_dates(session, order) == [{"date": "2027-02-14", "label": "去程"}]
        bookings = collect_bookings(session, order)
        assert len(bookings) == 1 and bookings[0]["label"] == "去程"
        assert bookings[0]["depart_time"] == "08:30"
        ics = build_order_ics(order, [], bookings=bookings)
        assert ics.count("BEGIN:VEVENT") == 1
        assert "DTSTART:20270214T083000" in ics


# ---------- 待付款超时 / 出行日期过期 ----------


class _Recorder:
    def __init__(self) -> None:
        self.order_updates = []

    def push_card_update(self, card, order) -> None:
        pass

    def push_deadline_warning(self, order, hours_left) -> None:
        pass

    def push_departure_warning(self, order, days_left) -> None:
        pass

    def push_order_update(self, order) -> None:
        self.order_updates.append(order.id)


def test_sweeper_releases_timed_out_payment_and_clears_dedupe(session_factory):
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.AWAITING_PAYMENT,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
        )
        order.payment_url = "https://router.feizhu.com/x"
        order.payment_total = 900
        order.payment_quantity = 1
        order.payment_leg = "out"
        order.payment_deadline_at = now_utc() - timedelta(minutes=1)
        order.last_notified_price = 900
        session.add(order)
        session.flush()
        order_id = order.id

    recorder = _Recorder()
    stats = Sweeper(session_factory, recorder).sweep_once()
    assert stats["payments_expired"] == 1
    assert recorder.order_updates == [order_id]
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.WATCHING
        assert order.payment_url is None and order.payment_deadline_at is None
        assert order.payment_leg is None
        assert order.last_notified_price is None
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.PAYMENT_ABANDONED in actions


def test_sweeper_expires_flight_order_when_trip_date_passed(session_factory):
    yesterday = (shanghai_now().date() - timedelta(days=1)).isoformat()
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": yesterday},
            valid_until=now_utc() + timedelta(days=5),
        )
        session.add(order)
        session.flush()
        order_id = order.id

    stats = Sweeper(session_factory, _Recorder()).sweep_once()
    assert stats["orders_expired"] == 1
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.EXPIRED
        receipt = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.EXPIRED)
        ).one()
        assert "出行日期已过" in receipt.detail["reason"]


def test_confirm_payment_rejects_after_deadline(session_factory, bus, executor):
    order_id = _watching_order_id(
        session_factory, quantity=1, conditions=_rt_conditions(), target="福州-成都 往返"
    )
    _confirm_leg(
        session_factory, executor, order_id, leg="out", date="2027-02-14", price=800, flight_no="OUT001"
    )
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).payment_deadline_at = now_utc() - timedelta(seconds=1)
    from app.engines.executor import ExecutionError

    with pytest.raises(ExecutionError, match="超时"):
        executor.confirm_payment(order_id)


# ---------- 已起飞 / 过去日期过滤 ----------


def test_poller_skips_departed_today_and_does_not_query_past_dates(
    session_factory, bus, monkeypatch
):
    # 固定本地时间为 10:00，避免测试在深夜运行时跨日导致 hour+2 回绕（时间敏感误报）
    fixed_now = shanghai_now().replace(hour=10, minute=0, second=0, microsecond=0)
    import app.services.real_flight as real_flight_module

    monkeypatch.setattr(real_flight_module, "shanghai_now", lambda: fixed_now)
    now_local = fixed_now
    today = now_local.date().isoformat()
    hour = now_local.hour
    departed_time = "09:00"
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": today},
            budget_max=1000,
            quantity=1,
        )
        order.valid_until = now_utc() + timedelta(days=5)
        session.add(order)
        session.flush()
        order_id = order.id

    MonitorEngine(session_factory, bus)
    source = FakeFlyAISource(
        {
            ("福州", "成都", today): [
                _flight("OLD001", 500, depart=departed_time),
                _flight(
                    "NEW001",
                    600,
                    depart=f"{(hour + 2) % 24:02d}:30",
                ),
            ]
        }
    )
    from app.services.real_flight import RealFlightPoller

    poller = RealFlightPoller(session_factory, bus, source)
    stats = poller.poll_once()
    assert stats["events"] == 1
    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "NEW001"

    # 昨天的待蹲日期不再发起查询
    yesterday = (now_local.date() - timedelta(days=1)).isoformat()
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).conditions = {"route": "福州-成都", "date": yesterday}
    source2 = FakeFlyAISource({})
    stats2 = RealFlightPoller(session_factory, bus, source2).poll_once()
    assert stats2["queries"] == 0


# ---------- 防重价再提醒策略 ----------


def test_expired_card_realerts_same_price_after_cooldown_but_rejected_does_not(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=1000, quantity=1)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(
        session_factory, bus, source, re_alert_cooldown_minutes=30
    )

    poller.poll_once()
    assert len(received) == 1
    # 卡片超时释放（卡片状态 EXPIRED），同价同航班
    with session_factory.begin() as session:
        card = session.scalars(select(DecisionCard)).one()
        card.status = CardStatus.EXPIRED
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
        session.get(DelegationOrder, order_id).last_notified_at = now_utc() - timedelta(minutes=5)
    poller.poll_once()  # 冷却未到
    assert len(received) == 1
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).last_notified_at = now_utc() - timedelta(minutes=31)
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
    poller.poll_once()  # 冷却已过 → 同价可再次提醒
    assert len(received) == 2

    # 用户主动拒绝：同价同航班不再打扰
    with session_factory.begin() as session:
        card = session.scalars(select(DecisionCard).order_by(DecisionCard.id.desc())).first()
        card.status = CardStatus.REJECTED
        order = session.get(DelegationOrder, order_id)
        order.status = OrderStatus.WATCHING
        order.last_notified_at = now_utc() - timedelta(days=2)
    poller.poll_once()
    assert len(received) == 2


def test_same_price_different_flight_realerts(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=1000, quantity=1)
    flights = [_flight("ZH9494", 960)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)
    poller.poll_once()
    assert len(received) == 1
    with session_factory.begin() as session:
        card = session.scalars(select(DecisionCard)).one()
        card.status = CardStatus.REJECTED
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
    # 原航班没了，同价的新航班出现：属于新机会
    flights[:] = [_flight("CA2766", 960)]
    poller.poll_once()
    assert len(received) == 2
    assert received[1]["payload"]["flight_no"] == "CA2766"


# ---------- 免打扰补发前复核 ----------


def test_quiet_hours_flush_revalidates_real_event_and_drops_sold_out(session_factory, bus):
    clock = {"local": datetime(2026, 12, 20, 23, 30)}
    engine = MonitorEngine(
        session_factory,
        bus,
        quiet_hours=(23, 7),
        local_now_fn=lambda: clock["local"],
        event_revalidator=lambda event: None,  # 模拟早上复核已售罄/无法核实
    )
    order_id = _watching_order_id(session_factory, budget=1200, quantity=1)
    with session_factory.begin() as session:
        event = _real_event(
            session,
            event_id="evt-quiet-1",
            payload={
                "flight_no": "ZH9494",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 900,
                "seats": 2,
                "depart_time": "10:00",
                "booking_url": "https://router.feizhu.com/zh9494",
                "source_type": "real",
            },
        )
        session.add(
            DecisionCard(
                order_id=order_id, event_id=event.id, title="旧卡", price=900, quantity=1,
                deadline_at=now_utc() + timedelta(minutes=15),
            )
        )  # 先不插卡，只测事件复核
        session.flush()
    # 注入事件（夜间只暂存，不生成卡）
    from app.enums import EventType as ET

    event_dict = {
        "event_id": "evt-quiet-1",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": event.payload,
        "occurred_at": now_utc().isoformat(),
    }
    with session_factory.begin() as session:
        session.query(DecisionCard).delete()
        session.flush()
    cards = engine.handle_event(event_dict)
    assert cards == []
    assert engine.deferred_count == 1
    clock["local"] = datetime(2026, 12, 21, 7, 0)
    assert engine.flush_deferred() == 1
    with session_factory() as session:
        assert session.scalars(select(DecisionCard)).all() == []
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING


def test_quiet_hours_flush_uses_revalidated_price(session_factory, bus):
    clock = {"local": datetime(2026, 12, 20, 23, 30)}
    calls: list[str] = []

    def revalidate(event: dict) -> dict:
        calls.append(event["event_id"])
        return {
            **event,
            "payload": {**event["payload"], "price": 700, "seats": 3},
        }

    engine = MonitorEngine(
        session_factory,
        bus,
        quiet_hours=(23, 7),
        local_now_fn=lambda: clock["local"],
        event_revalidator=revalidate,
    )
    order_id = _watching_order_id(session_factory, budget=1000, quantity=1)
    with session_factory.begin() as session:
        event = _real_event(
            session,
            event_id="evt-quiet-2",
            payload={
                "flight_no": "ZH9494",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 900,
                "seats": 2,
                "depart_time": "10:00",
                "booking_url": "https://router.feizhu.com/zh9494",
                "source_type": "real",
            },
        )
        payload = event.payload
    engine.handle_event(
        {
            "event_id": "evt-quiet-2",
            "source": "flight",
            "channel": "official",
            "type": "price_drop",
            "payload": payload,
            "occurred_at": now_utc().isoformat(),
        }
    )
    clock["local"] = datetime(2026, 12, 21, 7, 0)
    engine.flush_deferred()
    assert calls == ["evt-quiet-2"]
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.price == 700


# ---------- 日历 / 提醒时间 ----------


def test_calendar_uses_actual_event_date_time_and_both_legs():
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都 往返",
        conditions=_rt_conditions(),
    )
    order.id = 42
    bookings = [
        {
            "leg": "out", "label": "去程", "date": "2027-02-14", "depart_time": "08:30",
            "flight_no": "MU5108", "route": "福州-成都", "duration_min": 180,
        },
        {
            "leg": "back", "label": "回程", "date": "2027-02-21", "depart_time": "19:45",
            "flight_no": "MU5109", "route": "成都-福州", "duration_min": 190,
        },
    ]
    ics = build_order_ics(order, [], bookings=bookings)
    assert ics.count("BEGIN:VEVENT") == 2
    assert "DTSTART:20270214T083000" in ics
    assert "DTEND:20270214T113000" in ics
    assert "DTSTART:20270221T194500" in ics
    assert "MU5108" in ics and "MU5109" in ics and "去程" in ics and "回程" in ics


def test_calendar_window_order_ignores_hardcoded_fallback_date(session_factory):
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都",
        conditions={"route": "福州-成都", "date_start": "2027-02-15", "date_end": "2027-02-18"},
    )
    order.id = 43
    ics = build_order_ics(order, [])
    assert "20260101" not in ics
    assert "DTSTART:20270215T090000" in ics


def _executed(order_id: int, order_no: str) -> Receipt:
    return Receipt(
        order_id=order_id,
        action=ReceiptAction.EXECUTED,
        detail={"order_no": order_no},
        created_at=now_utc(),
    )


def test_day_reminder_uses_actual_depart_time_and_handles_red_eye(session_factory):
    class Rec:
        def __init__(self):
            self.reminders = []

        def notify_reminder(self, order, reminder):
            self.reminders.append(reminder)

    recorder = Rec()
    clock = {"local": datetime(2026, 12, 20, 3, 0)}
    assistant = ReminderAssistant(
        session_factory,
        recorder,
        now_fn=lambda: clock["local"] - timedelta(hours=8),
        local_now_fn=lambda: clock["local"],
        day_reminder_lead_hours=3,
    )
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="MU5108 福州-成都",
            conditions={"route": "福州-成都", "date": "2026-12-21"},
        )
        event = _real_event(
            session,
            event_id="evt-booking-morning",
            payload={
                "flight_no": "MU5108", "route": "福州-成都", "date": "2026-12-21",
                "depart_time": "07:00", "duration_min": 180, "price": 800, "seats": 2,
            },
        )
        session.add(order)
        session.flush()
        session.add(
            DecisionCard(
                order_id=order.id, event_id=event.id, title="t", price=800, quantity=1,
                deadline_at=now_utc() + timedelta(minutes=15), status=CardStatus.CONFIRMED,
            )
        )
        order_id = order.id

    assert assistant.on_trip_booked(order_id) is True
    # 12-21 03:59（起飞前 3h01m）：不推；04:00（提前 3h）：推
    clock["local"] = datetime(2026, 12, 21, 3, 59)
    assert assistant.tick()["day"] == 0
    clock["local"] = datetime(2026, 12, 21, 4, 0)
    assert assistant.tick()["day"] == 1
    day = [r for r in recorder.reminders if r["stage"] == "day"][-1]
    assert "今天出发" in day["title"] and "07:00" not in day["title"]
    # 起飞后不再补发
    clock["local"] = datetime(2026, 12, 21, 8, 0)
    assert assistant.tick()["day"] == 0

    # 红眼航班 00:30（次日）：前一天 21:30 推“即将出发”，不是“今天出发”
    recorder2 = Rec()
    clock2 = {"local": datetime(2026, 12, 20, 21, 0)}
    assistant2 = ReminderAssistant(
        session_factory,
        recorder2,
        now_fn=lambda: clock2["local"] - timedelta(hours=8),
        local_now_fn=lambda: clock2["local"],
        day_reminder_lead_hours=3,
    )
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="红眼 福州-成都",
            conditions={"route": "福州-成都", "date": "2026-12-21"},
        )
        event = _real_event(
            session,
            event_id="evt-booking-red-eye",
            payload={
                "flight_no": "MU5108", "route": "福州-成都", "date": "2026-12-21",
                "depart_time": "00:30", "duration_min": 180, "price": 600, "seats": 2,
            },
        )
        session.add(order)
        session.flush()
        session.add(
            DecisionCard(
                order_id=order.id, event_id=event.id, title="t", price=600, quantity=1,
                deadline_at=now_utc() + timedelta(minutes=15), status=CardStatus.CONFIRMED,
            )
        )
        order2_id = order.id
    assert assistant2.on_trip_booked(order2_id) is True
    clock2["local"] = datetime(2026, 12, 20, 21, 30)
    assert assistant2.tick()["day"] == 1
    day2 = [r for r in recorder2.reminders if r["stage"] == "day"][-1]
    assert "即将出发" in day2["title"]
    clock2["local"] = datetime(2026, 12, 20, 23, 0)
    assert assistant2.tick()["day"] == 0  # 幂等


# ---------- 价格历史口径 ----------


def _offer(session_factory, *, route, date, flight_no, price, observed_at, cabin="经济舱", direct="直达", airline="东航", depart="09:00", seats=5):
    with session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route=route,
                date=date,
                flight_no=flight_no,
                airline=airline,
                journey_type=direct,
                depart_time=depart,
                cabin_class=cabin,
                seats=seats,
                price=price,
                price_basis="final",
                source="real",
                observed_at=observed_at,
            )
        )


def test_history_low_trend_forecast_filter_by_cabin_direct(session_factory):
    from app.services.price_forecast import PriceForecastService
    from app.services.price_trend import build_price_trend

    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            conditions={
                "route": "福州-成都",
                "date": "2027-02-14",
                "cabin": "business",
                "direct_only": "true",
            },
        )
        session.add(order)
        session.flush()
        order_id = order.id

    # 固定到 UTC 02:00（上海 10:00）再回溯 3 天，避免本地 23 点后 +1h 跨自然日导致样本天数漂移
    base = now_utc().replace(hour=2, minute=0, second=0, microsecond=0) - timedelta(days=3)
    # 经济舱更便宜，但不是用户要的商务舱直飞
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="ECO1", price=500, observed_at=base, cabin="经济舱")
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="BUS1", price=1500, observed_at=base + timedelta(hours=1), cabin="商务舱")
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="BUS2", price=1400, observed_at=base + timedelta(days=1), cabin="商务舱")
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="BUS2", price=1400, observed_at=base + timedelta(days=2), cabin="商务舱")
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="TRN1", price=900, observed_at=base + timedelta(days=1), cabin="商务舱", direct="中转")

    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        trend = build_price_trend(session, order, days=30)
        assert [p["min_price"] for p in trend["points"]] == [1500, 1400, 1400]
        assert trend["low"] == 1400 and trend["latest"] == 1400

    forecast = PriceForecastService(session_factory, price_basis="final", now_fn=now_utc)
    report = forecast.build_forecast(order_id)
    assert report["sufficient_data"] is True
    assert report["history_low"] == 1400
    assert report["current_price"] == 1400


def test_poller_history_low_filters_preferences(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(
        session_factory,
        budget=3000,
        quantity=1,
        conditions={"route": "福州-成都", "date": "2027-02-14", "cabin": "business", "direct_only": "true"},
    )
    now = now_utc()
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="ECO1", price=500, observed_at=now - timedelta(days=1), cabin="经济舱")
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="BUS1", price=2000, observed_at=now - timedelta(days=1), cabin="商务舱")
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("BUS2", 1800, cabin="商务舱"),
            ]
        }
    )
    from app.services.real_flight import RealFlightPoller

    RealFlightPoller(session_factory, bus, source).poll_once()
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        joined = " ".join(card.reasons)
        assert "打破" in joined or "最低" in joined


def test_trend_roundtrip_includes_back_route(session_factory):
    from app.services.price_trend import build_price_trend

    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都 往返",
            conditions=_rt_conditions(),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    now = now_utc() - timedelta(days=1)
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="OUT1", price=800, observed_at=now)
    _offer(session_factory, route="成都-福州", date="2027-02-21", flight_no="BACK1", price=650, observed_at=now + timedelta(minutes=1))
    with session_factory() as session:
        trend = build_price_trend(session, session.get(DelegationOrder, order_id), days=7)
        assert trend["low"] == 650
        assert {p["route"] for p in trend["points"]} == {"福州-成都", "成都-福州"}


# ---------- 输入校验 / 城市覆盖 / 红眼解析 ----------


def test_api_rejects_invalid_flight_conditions(client):
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
        "user_id": "u_demo",
    }
    bad_cases = [
        {"conditions": {"route": "福州-成都", "date": "2020-01-01"}},  # 过去日期
        {"conditions": {"route": "福州-成都", "date_start": "2027-02-10", "date_end": "2027-03-10"}},  # 超 14 天
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "round_trip": "1"}},  # 缺回程
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "round_trip": "1", "back_date": "2027-02-20", "back_route": "福州-成都"}},  # 回程航线反了
        {"conditions": {"route": "福州-火星", "date": "2027-02-14"}},  # 未收录城市拒绝
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "flight_no": "bad"}},
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "time_pref": "夜"}},
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "date_start": "2027-02-14", "date_end": "2027-02-16"}},
    ]
    for patch in bad_cases:
        resp = client.post("/api/orders", json={**base, **patch})
        assert resp.status_code == 422, (patch, resp.text)


def test_user_created_flight_order_forces_live_only_server_side(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        reg = anon.post("/api/users/register").json()
        headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
        payload = {
            "target": "福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-02-14"},
            "quantity": 1,
            "budget_max": 800,
            "user_id": reg["user_id"],
        }
        resp = anon.post("/api/orders", json=payload, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["order"]["conditions"]["live_only"] == "true"


def test_update_order_rejects_invalid_date_range(session_factory):
    orders = OrderService(session_factory)
    from app.engines.order_parser import ParsedOrderSpec

    order = orders.create_from_spec(
        ParsedOrderSpec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=800,
        ),
        user_id="u_a",
    )
    orders.activate(order.id)
    with pytest.raises(OrderEditError):
        orders.update_order(
            order.id,
            {"date_start": "2027-02-10", "date_end": "2027-03-10", "date": None},
            text="改成窗口",
            parse_mode="structured",
        )


def test_missing_listed_cities_have_fees_and_adcode():
    for city, adcode in {
        "温州": "330300", "桂林": "450300", "丽江": "530700", "揭阳": "445200",
        "绵阳": "510700", "泸州": "510500", "宜宾": "511500", "南充": "511300", "万州": "500101",
    }.items():
        assert city_adcode(city) == adcode
        assert city_coordinates(city) is not None
    fees = compute_flight_fees(500, [("绵阳", "成都")])
    assert fees.fuel_surcharge == 80 and fees.airport_fee == 50


def test_parser_and_rule_engine_support_red_eye_flights():
    parser = OrderParser(None)
    parsed = parser.parse("帮我蹲2月14日福州到成都的凌晨机票，预算800，一张")
    assert parsed.conditions.get("time_pref") == "红眼"
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都",
        conditions={"route": "福州-成都", "date": "2027-02-14", "time_pref": "红眼"},
        quantity=1,
        budget_max=800,
    )
    event = {
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {"flight_no": "MU1", "date": "2027-02-14", "price": 600, "seats": 2, "depart_time": "01:20"},
    }
    assert RuleEngine().evaluate(order, event).passed is True


def test_flyai_transfer_parsing_keeps_all_segments_and_final_arrival():
    from app.services.real_flight import FlyAISource

    item = {
        "journeys": [
            {
                "journeyType": "中转",
                "totalDuration": "400",
                "segments": [
                    {
                        "depCityName": "福州", "arrCityName": "上海",
                        "depStationName": "福州长乐", "arrStationName": "上海虹桥",
                        "depDateTime": "2027-02-14 08:00:00", "arrDateTime": "2027-02-14 09:30:00",
                        "marketingTransportName": "东航", "marketingTransportNo": "MU1001",
                        "quantity": "5", "seatClassName": "经济舱",
                    },
                    {
                        "depCityName": "上海", "arrCityName": "成都",
                        "depStationName": "上海虹桥", "arrStationName": "成都天府",
                        "depDateTime": "2027-02-14 11:00:00", "arrDateTime": "2027-02-14 14:40:00",
                        "marketingTransportName": "东航", "marketingTransportNo": "MU2002",
                        "quantity": "5", "seatClassName": "经济舱",
                    },
                ],
            }
        ],
        "jumpUrl": "https://router.feizhu.com/transfer",
        "ticketPrice": "700",
    }
    parsed = FlyAISource._parse_item(item, "2027-02-14")
    assert parsed is not None
    assert parsed["stops"] == 1
    assert parsed["layover_min"] == 90
    assert parsed["arr_time"] == "14:40"
    assert parsed["dep_airport"] == "福州长乐"
    assert parsed["arr_airport"] == "成都天府"  # 最后一段到达机场，而不是中转点
    assert [s["flight_no"] for s in parsed["segments"]] == ["MU1001", "MU2002"]
    # 两段各收一次机建+燃油（福州-上海短途 80 + 上海-成都长途 150）
    assert parsed["airport_fee"] == 100
    assert parsed["fuel_surcharge"] == 230
    assert parsed["price"] == 1030


def test_shared_order_recipients_include_joined_members_and_ws_broadcast():
    import asyncio

    from app.enums import OrderStatus as OS
    from app.models import OrderMember, OrderShare
    from app.services.share_recipients import order_recipient_ids
    from app.services.ws_notifier import ConnectionManager

    from factories import make_order

    sf = None

    # 用独立内存库构造共享委托
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.db import init_db

    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    init_db(engine)
    sf = sessionmaker(bind=engine, expire_on_commit=False)
    with sf.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OS.WATCHING,
            target="福州-成都",
            user_id="u_owner",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
        )
        session.add(order)
        session.flush()
        share = OrderShare(order_id=order.id, code="ABCDEFGH", created_by="u_owner", active=True)
        session.add(share)
        session.flush()
        session.add_all(
            [
                OrderMember(order_id=order.id, user_id="u_owner", display_name="我", role="owner", status="joined"),
                OrderMember(order_id=order.id, user_id="u_friend", display_name="搭子", role="member", status="joined"),
                OrderMember(order_id=order.id, user_id="u_left", display_name="退出", role="member", status="left"),
            ]
        )
        session.flush()
        order_id = order.id
    assert set(order_recipient_ids(sf, order)) == {"u_owner", "u_friend"}

    class FakeWS:
        def __init__(self):
            self.messages = []

        async def send_json(self, message):
            self.messages.append(message)

    async def run_broadcast():
        manager = ConnectionManager()
        owner_ws, friend_ws, stranger_ws, admin_ws = FakeWS(), FakeWS(), FakeWS(), FakeWS()
        await manager.connect(owner_ws, user_id="u_owner", accepted=True)
        await manager.connect(friend_ws, user_id="u_friend", accepted=True)
        await manager.connect(stranger_ws, user_id="u_stranger", accepted=True)
        await manager.connect(admin_ws, is_admin=True, accepted=True)
        delivered = await manager.broadcast(
            {"type": "card"}, user_ids=order_recipient_ids(sf, order)
        )
        return delivered, owner_ws, friend_ws, stranger_ws, admin_ws

    delivered, owner_ws, friend_ws, stranger_ws, admin_ws = asyncio.run(run_broadcast())
    assert delivered == 3  # 发起人 + 搭子 + 管理员
    assert owner_ws.messages and friend_ws.messages and admin_ws.messages
    assert stranger_ws.messages == []
    engine.dispose()


def test_poller_filters_max_duration_and_latest_arrival(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(
        session_factory,
        budget=2000,
        quantity=1,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "max_duration_hours": "3",
            "arrive_before": "12:00",
        },
    )
    long_flight = _flight("LONG1", 500, depart="08:00")
    long_flight["duration_min"] = 300  # 13:00 到，超时长且晚于 12:00
    ok_flight = _flight("OK001", 900, depart="08:00")
    ok_flight["duration_min"] = 180  # 11:00 到
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [long_flight, ok_flight]})
    RealFlightPoller(session_factory, bus, source).poll_once()
    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "OK001"


def test_deferred_event_survives_restart_via_sqlite(session_factory, bus):
    clock = {"now": datetime(2026, 12, 20, 23, 30)}
    engine = MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: clock["now"]
    )
    order_id = _watching_order_id(session_factory, budget=1000, quantity=1)
    with session_factory.begin() as session:
        event = _real_event(
            session,
            event_id="evt-persist-1",
            payload={
                "flight_no": "ZH9494", "route": "福州-成都", "date": "2027-02-14",
                "price": 900, "seats": 2, "depart_time": "10:00",
                "booking_url": "https://router.feizhu.com/zh9494", "source_type": "real",
            },
        )
        payload = event.payload
    engine.handle_event(
        {
            "event_id": "evt-persist-1", "source": "flight", "channel": "official",
            "type": "price_drop", "payload": payload, "occurred_at": now_utc().isoformat(),
        }
    )
    assert engine.deferred_count == 1

    # 模拟进程重启：新引擎内存队列为空，但早上能从事务库恢复并补发
    clock["now"] = datetime(2026, 12, 21, 7, 0)
    engine2 = MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: clock["now"]
    )
    assert engine2.flush_deferred() == 1
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.order_id == order_id
        assert session.scalars(select(DeferredEvent)).all() == []


def test_roundtrip_forecast_switches_to_return_leg_after_outbound_paid(session_factory):
    from app.services.price_forecast import PriceForecastService

    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都 往返",
            conditions=_rt_conditions(),
            quantity=1,
            leg_progress={"out": 1, "back": 0},
        )
        session.add(order)
        session.flush()
        order_id = order.id
    base = now_utc() - timedelta(days=2)
    _offer(session_factory, route="福州-成都", date="2027-02-14", flight_no="OUT1", price=500, observed_at=base)
    _offer(session_factory, route="成都-福州", date="2027-02-21", flight_no="BACK1", price=700, observed_at=base)
    _offer(session_factory, route="成都-福州", date="2027-02-21", flight_no="BACK1", price=650, observed_at=base + timedelta(days=1))
    _offer(session_factory, route="成都-福州", date="2027-02-21", flight_no="BACK1", price=620, observed_at=base + timedelta(days=2))
    report = PriceForecastService(session_factory, price_basis="final", now_fn=now_utc).build_forecast(order_id)
    assert report["route"] == "成都-福州"
    assert report["current_price"] == 620
    assert report["history_low"] == 620


def test_migration_0004_adds_columns_to_legacy_orders(tmp_path):
    from sqlalchemy import create_engine

    from app.db import init_db

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy_orders.db'}")
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE delegation_orders (id INTEGER PRIMARY KEY, user_id VARCHAR(64), "
                    "target VARCHAR(256), category VARCHAR(32), conditions JSON, quantity INTEGER, "
                    "budget_max INTEGER, alternatives JSON, valid_until DATETIME, notify_policy VARCHAR(32), "
                    "allowed_channels JSON, status VARCHAR(32), last_notified_price INTEGER, "
                    "last_notified_leg VARCHAR(8), payment_url VARCHAR(512), payment_total INTEGER, "
                    "payment_quantity INTEGER, created_at DATETIME, updated_at DATETIME)"
                )
            )
        init_db(engine)
        cols = {c["name"] for c in inspect(engine).get_columns("delegation_orders")}
        assert {
            "leg_progress", "payment_leg", "payment_deadline_at",
            "last_notified_at", "last_notified_date", "last_notified_flight",
        } <= cols
    finally:
        engine.dispose()
