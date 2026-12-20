"""执行器测试：确认下单全流程、部分成交更新、拒绝回蹲、售罄兜底。"""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.executor import ExecutionError, Executor
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.mock import MockFlightService, MockRestaurantService, MockScalperSource, MockTicketService
from app.models import DecisionCard, DelegationOrder, Receipt
from app.services.clock import now_utc

from factories import make_order


@pytest.fixture()
def ticket(session_factory, bus) -> MockTicketService:
    return MockTicketService(session_factory, bus)


@pytest.fixture()
def restaurant(session_factory, bus) -> MockRestaurantService:
    return MockRestaurantService(session_factory, bus)


@pytest.fixture()
def flight(session_factory, bus) -> MockFlightService:
    return MockFlightService(session_factory, bus)


@pytest.fixture()
def scalper(session_factory, bus) -> MockScalperSource:
    return MockScalperSource(session_factory, bus)


@pytest.fixture()
def executor(session_factory, ticket, restaurant, flight) -> Executor:
    return Executor(
        session_factory,
        {
            OrderCategory.TICKET: ticket,
            OrderCategory.RESTAURANT: restaurant,
            OrderCategory.FLIGHT: flight,
        },
    )


def _watching_ticket_order(session_factory, **overrides) -> DelegationOrder:
    """落库一张蹲守中的票务订单，返回（detach 状态可读）。"""
    with session_factory.begin() as session:
        order = make_order(**overrides)
        order.status = OrderStatus.WATCHING
        session.add(order)
    return order


def _triggered_card(session_factory, order: DelegationOrder, event_payload: dict) -> DecisionCard:
    """制造事件并让订单进入 TRIGGERED，返回生成的决策卡。"""
    with session_factory.begin() as session:
        from factories import make_event

        event = make_event(payload=event_payload)
        session.add(event)
        session.flush()
        session.add(DecisionCard(
            order_id=order.id,
            event_id=event.id,
            title=f"{order.target}：退票出现！",
            price=event_payload["price"],
            quantity=event_payload["quantity"],
            deadline_at=now_utc() + timedelta(minutes=15),
        ))
        session.get(DelegationOrder, order.id).status = OrderStatus.TRIGGERED
    with session_factory() as session:
        return session.scalars(select(DecisionCard)).one()


def test_confirm_full_quantity_executes_order(session_factory, executor, ticket):
    order = _watching_ticket_order(session_factory)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=3)
    card = _triggered_card(
        session_factory, order,
        {"target": "周六·梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )

    card, order, booking = executor.confirm_card(card.id)

    assert card.status is CardStatus.CONFIRMED
    assert order.status is OrderStatus.EXECUTED
    assert booking["order_no"].startswith("TK-")
    assert booking["total_price"] == 360

    with session_factory() as session:
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.CONFIRMED in actions
        assert ReceiptAction.EXECUTED in actions


def test_confirm_partial_updates_order_and_keeps_watching(session_factory, executor, ticket):
    """机票降价但只剩一张：部分成交，委托单 2→1 回蹲守。"""
    order = _watching_ticket_order(session_factory)  # 先建票务单复用工厂
    # 改造成航班订单
    with session_factory.begin() as session:
        row = session.get(DelegationOrder, order.id)
        row.category = OrderCategory.FLIGHT
        row.target = "MU5108"
        row.quantity = 2
        row.budget_max = 800
    flight = executor._services[OrderCategory.FLIGHT]
    flight.emit_price_drop("MU5108", "2027-02-14", price=780, seats=1)

    with session_factory.begin() as session:
        from factories import make_event

        event = make_event(
            payload={"flight_no": "MU5108", "date": "2027-02-14", "price": 780, "seats": 1}
        )
        session.add(event)
        session.flush()
        session.add(DecisionCard(
            order_id=order.id, event_id=event.id, title="MU5108：降价出现！（仅剩 1 张）",
            price=780, quantity=1, deadline_at=now_utc() + timedelta(minutes=15),
        ))
        session.get(DelegationOrder, order.id).status = OrderStatus.TRIGGERED

    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()

    card, order, booking = executor.confirm_card(card.id)

    assert booking["total_price"] == 780
    assert order.status is OrderStatus.WATCHING
    assert order.quantity == 1  # 自动更新：继续蹲第二张

    with session_factory() as session:
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.UPDATED in actions
        detail = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.UPDATED)
        ).one().detail
        assert detail["quantity_before"] == 2
        assert detail["quantity_after"] == 1


def test_confirm_after_sold_out_returns_to_watching(session_factory, executor, ticket):
    """确认时官方渠道已售罄：卡片作废、订单回蹲守、留失败回执。"""
    order = _watching_ticket_order(session_factory)
    card = _triggered_card(
        session_factory, order,
        {"target": "周六·梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )
    # 不注入库存 → book 时必售罄

    with pytest.raises(ExecutionError):
        executor.confirm_card(card.id)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.WATCHING
        reloaded_card = session.get(DecisionCard, card.id)
        assert reloaded_card.status is CardStatus.EXPIRED
        failed = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.EXECUTION_FAILED)
        ).one()
        assert "库存不足" in failed.detail["reason"]


def test_reject_returns_order_to_watching(session_factory, executor, ticket):
    order = _watching_ticket_order(session_factory)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    card = _triggered_card(
        session_factory, order,
        {"target": "周六·梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )

    card, order = executor.reject_card(card.id)

    assert card.status is CardStatus.REJECTED
    assert order.status is OrderStatus.WATCHING
    with session_factory() as session:
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.REJECTED in actions


def test_double_confirm_raises(session_factory, executor, ticket):
    order = _watching_ticket_order(session_factory)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    card = _triggered_card(
        session_factory, order,
        {"target": "周六·梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )
    executor.confirm_card(card.id)

    with pytest.raises(ExecutionError):
        executor.confirm_card(card.id)


def test_confirm_after_deadline_is_rejected(session_factory, executor, ticket):
    """deadline 已过但清扫器尚未释放的空档期：确认必须被拒绝。"""
    order = _watching_ticket_order(session_factory)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    card = _triggered_card(
        session_factory, order,
        {"target": "周六·梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )
    # 直接把卡片截止时间改到过去（模拟"过期但还没被 30 秒清扫器发现"的空档）
    with session_factory.begin() as session:
        from sqlalchemy import update

        session.execute(
            update(DecisionCard).where(DecisionCard.id == card.id).values(deadline_at=now_utc() - timedelta(seconds=1))
        )

    with pytest.raises(ExecutionError, match="确认窗口"):
        executor.confirm_card(card.id)

    # 状态未被动过，等待清扫器释放
    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.TRIGGERED


def test_confirm_missing_card_raises(session_factory, executor):
    with pytest.raises(LookupError):
        executor.confirm_card(999)
