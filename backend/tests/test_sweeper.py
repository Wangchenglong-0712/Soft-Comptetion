"""清扫器测试：卡片超时释放、有效期放弃、临近截止提醒。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.enums import CardStatus, OrderStatus, ReceiptAction
from app.models import DelegationOrder, DecisionCard, Receipt
from app.services.clock import now_utc
from app.services.sweeper import Sweeper

from factories import make_event, make_order


class RecorderNotifier:
    """记录推送的桩通知器。"""

    def __init__(self) -> None:
        self.card_updates: list[tuple[int, str]] = []
        self.deadline_warnings: list[tuple[int, float]] = []
        self.departure_warnings: list[tuple[int, str]] = []

    def push_card_update(self, card, order) -> None:
        self.card_updates.append((card.id, order.status.value))

    def push_deadline_warning(self, order, hours_left) -> None:
        self.deadline_warnings.append((order.id, hours_left))

    def push_departure_warning(self, order, days_left) -> None:
        self.departure_warnings.append((order.id, days_left))


@pytest.fixture()
def recorder() -> RecorderNotifier:
    return RecorderNotifier()


@pytest.fixture()
def sweeper(session_factory, recorder) -> Sweeper:
    return Sweeper(session_factory, recorder)


def _triggered_order_with_card(session_factory, *, deadline_offset: timedelta) -> tuple[int, int]:
    """造一个 TRIGGERED 订单 + pending 卡片。返回 (order_id, card_id)。"""
    with session_factory.begin() as session:
        order = make_order()
        order.status = OrderStatus.TRIGGERED
        event = make_event()
        session.add_all([order, event])
        session.flush()
        card = DecisionCard(
            order_id=order.id,
            event_id=event.id,
            title="退票出现",
            price=180,
            quantity=2,
            deadline_at=now_utc() + deadline_offset,
        )
        session.add(card)
        session.flush()
        return order.id, card.id


def test_expired_card_releases_order_back_to_watching(session_factory, sweeper, recorder):
    order_id, card_id = _triggered_order_with_card(
        session_factory, deadline_offset=timedelta(seconds=-1)
    )

    stats = sweeper.sweep_once()

    assert stats["cards_expired"] == 1
    with session_factory() as session:
        card = session.get(DecisionCard, card_id)
        order = session.get(DelegationOrder, order_id)
        assert card.status is CardStatus.EXPIRED
        assert order.status is OrderStatus.WATCHING
        expired_receipt = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.CARD_EXPIRED)
        ).one()
        assert expired_receipt.order_id == order_id

    assert recorder.card_updates == [(card_id, "watching")]


def test_fresh_card_is_untouched(session_factory, sweeper):
    order_id, card_id = _triggered_order_with_card(
        session_factory, deadline_offset=timedelta(minutes=14)
    )

    stats = sweeper.sweep_once()

    assert stats["cards_expired"] == 0
    with session_factory() as session:
        card = session.get(DecisionCard, card_id)
        assert card.status is CardStatus.PENDING
        assert session.get(DelegationOrder, order_id).status is OrderStatus.TRIGGERED


def test_stale_order_is_expired_with_receipt(session_factory, sweeper):
    with session_factory.begin() as session:
        order = make_order()
        order.status = OrderStatus.WATCHING
        order.valid_until = now_utc() - timedelta(hours=1)
        session.add(order)
        session.flush()
        order_id = order.id

    stats = sweeper.sweep_once()

    assert stats["orders_expired"] == 1
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status is OrderStatus.EXPIRED
        receipt = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.EXPIRED)
        ).one()
        assert receipt.order_id == order_id


def test_deadline_warning_sent_once(session_factory, sweeper, recorder):
    with session_factory.begin() as session:
        order = make_order()
        order.status = OrderStatus.WATCHING
        order.valid_until = now_utc() + timedelta(hours=5)
        session.add(order)
        session.flush()
        order_id = order.id

    first = sweeper.sweep_once()
    assert first["deadline_warnings"] == 1
    assert recorder.deadline_warnings == [(order_id, 5.0)]

    # 同一委托单不重复提醒
    second = sweeper.sweep_once()
    assert second["deadline_warnings"] == 0
    assert len(recorder.deadline_warnings) == 1


def test_no_warning_for_far_deadline(session_factory, sweeper, recorder):
    with session_factory.begin() as session:
        order = make_order()
        order.status = OrderStatus.WATCHING
        order.valid_until = now_utc() + timedelta(days=3)
        session.add(order)

    stats = sweeper.sweep_once()
    assert stats["deadline_warnings"] == 0
    assert recorder.deadline_warnings == []


def _flight_order_for_trip(session_factory, trip_date_iso: str) -> int:
    from app.enums import OrderCategory

    with session_factory.begin() as session:
        order = make_order(category=OrderCategory.FLIGHT, target="福州-成都")
        order.status = OrderStatus.WATCHING
        order.conditions = {"route": "福州-成都", "date": trip_date_iso}
        order.valid_until = now_utc() + timedelta(days=5)
        session.add(order)
        session.flush()
        return order.id


def test_departure_warning_when_flight_is_tomorrow(session_factory, sweeper, recorder):
    """起飞前提醒：出行日期就在明天、还没蹲到 → 提醒一次“要不要放宽条件”。"""
    from app.services.clock import utc_to_local

    tomorrow = (utc_to_local(now_utc()).date() + timedelta(days=1)).isoformat()
    order_id = _flight_order_for_trip(session_factory, tomorrow)

    stats = sweeper.sweep_once()

    assert stats["departure_warnings"] == 1
    assert recorder.departure_warnings == [(order_id, "明天")]
    # 只提醒一次
    assert sweeper.sweep_once()["departure_warnings"] == 0


def test_no_departure_warning_for_far_flight(session_factory, sweeper, recorder):
    future = (now_utc() + timedelta(days=10)).date().isoformat()
    _flight_order_for_trip(session_factory, future)

    assert sweeper.sweep_once()["departure_warnings"] == 0
    assert recorder.departure_warnings == []


def test_warned_state_is_pruned_and_resettable(session_factory, sweeper, recorder):
    """提醒去重集合：reset_state 清空（防 id 复用漏提醒）；离开蹲守的旧 id 自动清理。"""
    with session_factory.begin() as session:
        order = make_order()
        order.status = OrderStatus.WATCHING
        order.valid_until = now_utc() + timedelta(hours=5)
        session.add(order)
        session.flush()
        order_id = order.id

    assert sweeper.sweep_once()["deadline_warnings"] == 1
    assert order_id in sweeper._warned

    # 演示重置：内存状态清空，同一 id 仍可再次提醒
    sweeper.reset_state()
    assert sweeper._warned == set() and sweeper._departure_warned == set()
    assert sweeper.sweep_once()["deadline_warnings"] == 1

    # 订单取消（不再蹲守）后：旧 id 从去重集合中清理，避免集合无限增长
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.CANCELLED
    sweeper.sweep_once()
    assert order_id not in sweeper._warned
    assert sweeping_warned_empty(sweeper)


def sweeping_warned_empty(sweeper) -> bool:
    return len(sweeper._warned) == 0 and len(sweeper._departure_warned) == 0


def test_sweeper_calls_after_sweep_hook(session_factory, recorder):
    """每轮清扫结束后调用后置钩子（运行时用于补发免打扰暂存事件）。"""
    calls: list[int] = []
    sweeper = Sweeper(session_factory, recorder, after_sweep=lambda: calls.append(1))
    sweeper.sweep_once()
    sweeper.sweep_once()
    assert calls == [1, 1]


def test_sweeper_hook_failure_does_not_break_sweep(session_factory, recorder):
    def boom() -> None:
        raise RuntimeError("hook failed")

    sweeper = Sweeper(session_factory, recorder, after_sweep=boom)
    stats = sweeper.sweep_once()  # 不应抛异常
    assert stats["cards_expired"] == 0


def test_after_sweep_runs_deferred_flush_and_reminder_tick(runtime):
    """清扫后置钩子：先补发免打扰暂存事件，再跑一轮出行提醒（订票成功 + 出发前一天）。"""
    from datetime import datetime

    from app.enums import OrderCategory, OrderStatus, ReceiptAction
    from app.models import Receipt, TripReminderDispatch

    fixed_local = datetime(2026, 12, 20, 10, 0)
    fixed_utc = fixed_local - timedelta(hours=8)
    runtime.reminder_assistant._local_now_fn = lambda: fixed_local
    runtime.reminder_assistant._now_fn = lambda: fixed_utc

    with runtime.session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="MU5108 福州-成都",
            user_id="u_demo",
            conditions={"route": "福州-成都", "date": "2026-12-21"},
            valid_until=fixed_utc + timedelta(days=30),
        )
        session.add(order)
        session.flush()
        order_id = order.id

    runtime.sweeper._after_sweep()

    with runtime.session_factory() as session:
        stages = {
            (d.stage, d.trip_date, d.order_id)
            for d in session.scalars(select(TripReminderDispatch)).all()
        }
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
    assert ("booked", "", order_id) in stages
    assert ("eve", "2026-12-21", order_id) in stages
    assert actions.count(ReceiptAction.TRIP_REMINDER) == 2
