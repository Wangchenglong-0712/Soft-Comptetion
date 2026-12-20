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

    def push_card_update(self, card, order) -> None:
        self.card_updates.append((card.id, order.status.value))

    def push_deadline_warning(self, order, hours_left) -> None:
        self.deadline_warnings.append((order.id, hours_left))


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
