"""场景补全回归（二）：待付款闭环、委托级通知/免打扰、空结果与按航线熔断。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.engines.executor import ExecutionError, Executor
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
from app.main import create_app
from app.models import DecisionCard, DelegationOrder, MonitorEvent, Receipt
from app.services.clock import now_utc
from app.services.notifier import MultiNotifier
from app.services.real_flight import RealFlightPoller
from app.services.reminder_assistant import ReminderAssistant
from app.services.source_health import SourceHealthTracker
from app.services.sweeper import Sweeper

from factories import make_order
from test_real_flight import FakeFlyAISource, _flight, _watching_order_id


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


class PaymentRecorder:
    def __init__(self) -> None:
        self.changes: list[dict] = []
        self.warnings: list[tuple[int, float]] = []

    def notify_payment_change(self, order, info) -> None:
        self.changes.append({"order_id": order.id, **info})

    def push_payment_warning(self, order, minutes_left: float) -> None:
        self.warnings.append((order.id, minutes_left))


def _confirm_real_payment_link(session_factory, executor, *, price=960, old_url="https://old.example/zh9494"):
    order_id = _watching_order_id(session_factory, budget=2000, quantity=2)
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-pay-monitor-1",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={
                "flight_no": "ZH9494",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": price,
                "seats": 9,
                "depart_time": "18:50",
                "duration_min": 185,
                "booking_url": old_url,
                "source_type": "real",
            },
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=price,
            quantity=2,
            deadline_at=now_utc() + timedelta(minutes=15),
        )
        session.add(card)
        session.flush()
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        card_id = card.id
    executor.confirm_card(card_id)
    return order_id


# ---------- 待付款期间行情/链接监测 ----------


def test_awaiting_payment_poller_detects_price_link_and_soldout_changes(
    session_factory, bus, executor
):
    order_id = _confirm_real_payment_link(session_factory, executor)
    recorder = PaymentRecorder()
    flights = [_flight("ZH9494", 800)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    poller = RealFlightPoller(session_factory, bus, source, notifier=recorder)

    # 待付款期间继续巡检：降价 + 链接变化 → 提醒并更新官方链接
    first = poller.poll_once()
    assert first["payment_notices"] == 1
    assert len(recorder.changes) == 1
    change = recorder.changes[0]
    assert change["order_id"] == order_id
    assert "price_down" in change["kind"] and "link_changed" in change["kind"]
    assert change["old_price"] == 960 and change["new_price"] == 800
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.AWAITING_PAYMENT
        assert order.payment_url == "https://router.feizhu.com/ZH9494"
        assert order.payment_monitor_state["price"] == 800
        assert order.payment_monitor_state["kind"] == change["kind"]
        assert "¥960 → ¥800" in order.payment_monitor_state["notice"]
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.PAYMENT_CHANGE_NOTICE in actions

    # 状态未再变化：不重复提醒
    second = poller.poll_once()
    assert second.get("payment_notices") is None
    assert len(recorder.changes) == 1

    # 航班售罄/查不到 → 提醒不要付款
    flights.clear()
    third = poller.poll_once()
    assert third["payment_notices"] == 1
    assert recorder.changes[-1]["kind"] == "unavailable"
    with session_factory() as session:
        state = session.get(DelegationOrder, order_id).payment_monitor_state
        assert state["available"] is False
        assert "售罄" in state["notice"]

    # 再次空结果不重复轰炸
    fourth = poller.poll_once()
    assert fourth.get("payment_notices") is None
    assert len(recorder.changes) == 2

    # 重新有票且比锁定价便宜 → available_again + price_down
    flights[:] = [_flight("ZH9494", 900)]
    fifth = poller.poll_once()
    assert fifth["payment_notices"] == 1
    assert "available_again" in recorder.changes[-1]["kind"]
    assert "price_down" in recorder.changes[-1]["kind"]


def test_awaiting_payment_price_up_notice(session_factory, bus, executor):
    order_id = _confirm_real_payment_link(
        session_factory, executor, price=900, old_url="https://router.feizhu.com/ZH9494"
    )
    recorder = PaymentRecorder()
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("ZH9494", 1000)]})
    poller = RealFlightPoller(session_factory, bus, source, notifier=recorder)
    stats = poller.poll_once()
    assert stats["payment_notices"] == 1
    info = recorder.changes[0]
    assert info["kind"] == "price_up"
    assert "涨价" in info["message"] and "没付，继续盯" in info["message"]
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.AWAITING_PAYMENT


# ---------- 待付款到期前催办与状态校验 ----------


def test_sweeper_warns_before_payment_deadline_once(session_factory):
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.AWAITING_PAYMENT,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
        )
        order.payment_url = "https://router.feizhu.com/x"
        order.payment_total = 900
        order.payment_quantity = 1
        order.payment_deadline_at = now_utc() + timedelta(minutes=10)
        session.add(order)
        session.flush()
        order_id = order.id

    recorder = PaymentRecorder()
    sweeper = Sweeper(session_factory, recorder, payment_warn_minutes=15)
    stats = sweeper.sweep_once()
    assert stats["payment_warnings"] == 1
    assert len(recorder.warnings) == 1 and recorder.warnings[0][0] == order_id
    assert 9 <= recorder.warnings[0][1] <= 10
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.payment_warned_at is not None
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.PAYMENT_EXPIRING in actions

    # 同一笔待付款只催办一次
    assert sweeper.sweep_once()["payment_warnings"] == 0
    assert len(recorder.warnings) == 1


def test_sweeper_does_not_warn_payment_deadline_far_away(session_factory):
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.AWAITING_PAYMENT,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
        )
        order.payment_url = "https://router.feizhu.com/x"
        order.payment_total = 900
        order.payment_quantity = 1
        order.payment_deadline_at = now_utc() + timedelta(minutes=45)
        session.add(order)
        session.flush()
    recorder = PaymentRecorder()
    stats = Sweeper(session_factory, recorder, payment_warn_minutes=15).sweep_once()
    assert stats["payment_warnings"] == 0
    assert recorder.warnings == []


def test_confirm_payment_validates_payment_state(session_factory, bus, executor):
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.AWAITING_PAYMENT,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
        )
        order.payment_url = "https://router.feizhu.com/x"
        order.payment_total = None  # 状态异常：缺金额
        order.payment_quantity = 1
        order.payment_deadline_at = now_utc() + timedelta(minutes=30)
        session.add(order)
        session.flush()
        order_id = order.id
    with pytest.raises(ExecutionError, match="状态异常"):
        executor.confirm_payment(order_id)

    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        order.payment_total = 900
        order.payment_url = "javascript:alert(1)"
    with pytest.raises(ExecutionError, match="链接无效"):
        executor.confirm_payment(order_id)


# ---------- 委托级免打扰与通知方式 ----------


def _flight_order(session_factory, *, user_id: str, conditions_extra: dict | None = None) -> int:
    conditions = {"route": "福州-成都", "date": "2027-02-14", **(conditions_extra or {})}
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            user_id=user_id,
            conditions=conditions,
            quantity=1,
            budget_max=2000,
        )
        session.add(order)
        session.flush()
        order_id = order.id
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id=f"evt-quiet-{user_id}",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={
                "flight_no": "ZH9494",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 800,
                "seats": 5,
                "depart_time": "10:00",
                "booking_url": "https://router.feizhu.com/zh9494",
                "source_type": "real",
                "adcode": "",
            },
        )
        session.add(event)
        session.flush()
    return order_id


def test_per_order_quiet_hours_override_global(session_factory, bus):
    clock = {"now": datetime(2026, 12, 20, 23, 30)}
    engine = MonitorEngine(
        session_factory,
        bus,
        quiet_hours=(23, 7),
        local_now_fn=lambda: clock["now"],
    )
    # 全局 23–7 静默，但 A 委托自定义 1–6 点静默 → 23:30 对 A 不静默
    order_a = _flight_order(
        session_factory, user_id="u_a", conditions_extra={"quiet_start": "1", "quiet_end": "6"}
    )
    order_b = _flight_order(session_factory, user_id="u_b")  # 沿用全局 23–7 → 静默
    with session_factory() as session:
        payload = session.scalars(
            select(MonitorEvent).where(MonitorEvent.event_id == "evt-quiet-u_a")
        ).one().payload
    event = {
        "event_id": "evt-quiet-u_a",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": payload,
        "occurred_at": now_utc().isoformat(),
    }
    cards = engine.handle_event(event)
    assert len(cards) == 1
    assert cards[0].order_id == order_a
    assert engine.deferred_count == 1  # B 仍静默，事件保留待补发

    # A 的 1–6 点自定义静默在凌晨生效；B 沿用全局 23–7 也在静默
    clock["now"] = datetime(2026, 12, 21, 2, 0)
    with session_factory() as session:
        order_a_now = session.get(DelegationOrder, order_a)
        order_b_now = session.get(DelegationOrder, order_b)
        assert engine._in_quiet_hours(order_a_now) is True
        assert engine._in_quiet_hours(order_b_now) is True


def test_reminder_assistant_respects_per_order_quiet_hours(session_factory):
    class Recorder:
        def __init__(self):
            self.reminders = []

        def notify_reminder(self, order, reminder):
            self.reminders.append(reminder)

    recorder = Recorder()
    clock = {"local": datetime(2026, 12, 20, 23, 30)}
    assistant = ReminderAssistant(
        session_factory,
        recorder,
        now_fn=lambda: clock["local"] - timedelta(hours=8),
        local_now_fn=lambda: clock["local"],
        quiet_hours=(23, 7),
    )
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="MU5108 福州-成都",
            conditions={
                "route": "福州-成都",
                "date": "2026-12-25",
                "quiet_start": "1",
                "quiet_end": "6",
            },
        )
        session.add(order)
        session.flush()
        order_id = order.id
    # 全局静默 23–7，但订单自定义 1–6 点：23:30 应正常推送
    assert assistant.on_trip_booked(order_id) is True
    assert [r["stage"] for r in recorder.reminders] == ["booked"]


def test_multi_notifier_respects_notify_external_false():
    class Collector:
        def __init__(self, *, in_app: bool):
            self.is_in_app = in_app
            self.calls: list[str] = []

        def notify(self, order, card):
            self.calls.append("notify")

        def notify_blocked(self, order, event, violations):
            self.calls.append("blocked")

        def notify_reminder(self, order, reminder):
            self.calls.append("reminder")

        def notify_payment_change(self, order, info):
            self.calls.append("payment_change")

    in_app, external = Collector(in_app=True), Collector(in_app=False)
    multi = MultiNotifier([in_app, external])
    order_default = make_order()
    order_silent = make_order(conditions={"date": "2026-12-26", "notify_external": "false"})
    card = DecisionCard(
        order_id=1, event_id=1, title="t", price=1, quantity=1, deadline_at=now_utc()
    )
    multi.notify(order_default, card)
    multi.notify_reminder(order_default, {"title": "r"})
    multi.notify_payment_change(order_default, {"message": "m"})
    assert in_app.calls == ["notify", "reminder", "payment_change"]
    assert external.calls == ["notify", "reminder", "payment_change"]

    in_app.calls.clear()
    external.calls.clear()
    multi.notify(order_silent, card)
    multi.notify_reminder(order_silent, {"title": "r"})
    multi.notify_payment_change(order_silent, {"message": "m"})
    assert in_app.calls == ["notify", "reminder", "payment_change"]
    assert external.calls == []


def test_api_validates_per_order_notification_settings(client):
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
        "user_id": "u_demo",
    }
    bad = [
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "quiet_start": "23"}},
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "quiet_start": "24", "quiet_end": "7"}},
        {"conditions": {"route": "福州-成都", "date": "2027-02-14", "notify_external": "maybe"}},
    ]
    for patch in bad:
        resp = client.post("/api/orders", json={**base, **patch})
        assert resp.status_code == 422, (patch, resp.text)
    ok = client.post(
        "/api/orders",
        json={
            **base,
            "conditions": {
                "route": "福州-成都",
                "date": "2027-02-14",
                "quiet_start": "23",
                "quiet_end": "7",
                "notify_external": "false",
            },
        },
    )
    assert ok.status_code == 200, ok.text


# ---------- 数据源空结果与按航线熔断 ----------


class RouteSource:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def search_flights(self, origin, dest, date):
        self.calls.append((origin, dest, date))
        if origin == "福州":
            return []  # 空结果：不再视为健康
        return [
            {
                "flight_no": "CA1501",
                "airline": "国航",
                "journey_type": "直达",
                "depart_time": "10:00",
                "date": date,
                "price": 600,
                "seats": 9,
                "cabin_class": "经济舱",
                "duration_min": 120,
                "dep_airport": "北京",
                "arr_airport": "上海",
                "booking_url": "https://router.feizhu.com/ca1501",
            }
        ]


def test_empty_results_count_as_failures_and_route_circuit_is_isolated(session_factory, bus):
    _watching_order_id(
        session_factory,
        target="福州-成都",
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    _watching_order_id(
        session_factory,
        target="北京-上海",
        conditions={"route": "北京-上海", "date": "2027-02-14"},
    )
    tracker = SourceHealthTracker(
        session_factory, source="flyai", failure_threshold=3, base_cooldown_seconds=600
    )
    source = RouteSource()
    poller = RealFlightPoller(session_factory, bus, source, health_tracker=tracker)

    for _ in range(3):
        stats = poller.poll_once()
        assert stats["queries"] == 2
        assert stats["empty"] == 1
    assert tracker.status("flyai:福州-成都")["state"] == "open"
    assert "空结果" in (tracker.status("flyai:福州-成都")["last_error"] or "")
    assert tracker.status("flyai:北京-上海")["state"] == "closed"

    # 第 4 轮：福州航线被按航线熔断跳过，北京航线照常查询
    calls_before = len(source.calls)
    stats = poller.poll_once()
    assert stats["skipped_routes"] == 1
    assert stats["queries"] == 1
    assert "empty" not in stats
    new_calls = source.calls[calls_before:]
    assert new_calls == [("北京", "上海", "2027-02-14")]
    assert tracker.status("flyai:福州-成都")["state"] == "open"
    assert tracker.status("flyai:北京-上海")["state"] == "closed"
