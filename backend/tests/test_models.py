"""核心数据模型测试：四张表的建表、关系、约束、默认值。"""

from datetime import timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import DecisionCard, DelegationOrder, Receipt
from app.models.base import now_utc
from factories import make_event, make_order


def test_order_roundtrip_and_defaults(session_factory):
    with session_factory() as session:
        session.add(make_order())
        session.commit()

    with session_factory() as session:
        order = session.scalars(select(DelegationOrder)).one()
        # 枚举字段读出即为枚举成员（str_enum 存 value）
        assert order.status is OrderStatus.DRAFT
        assert order.category is OrderCategory.TICKET
        assert order.notify_policy.value == "ask_first"
        # JSON 字段完整往返
        assert order.conditions == {"date": "2026-12-26"}
        assert order.alternatives == ["周日场"]
        assert order.allowed_channels == ["official"]
        assert order.user_id == "u_demo"
        assert order.quantity == 2
        assert order.budget_max == 200


def test_order_relationships_to_cards_and_receipts(session_factory):
    with session_factory() as session:
        order = make_order()
        event = make_event()
        session.add_all([order, event])
        session.flush()
        session.add(
            Receipt(
                order_id=order.id,
                action=ReceiptAction.CREATED,
                detail={"input": "帮我蹲周六展览退票，预算200，两张"},
            )
        )
        session.add(
            DecisionCard(
                order_id=order.id,
                event_id=event.id,
                title="周六·梵高光影艺术展：退票出现！",
                price=180,
                quantity=2,
                deadline_at=now_utc() + timedelta(minutes=15),
            )
        )
        session.commit()
        order_id = order.id

    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert [r.action for r in order.receipts] == [ReceiptAction.CREATED]
        assert len(order.cards) == 1
        card = order.cards[0]
        assert card.status is CardStatus.PENDING
        assert card.reasons == []
        assert card.order is order


def test_delete_order_cascades_cards(session_factory):
    with session_factory() as session:
        order = make_order()
        event = make_event()
        session.add_all([order, event])
        session.flush()
        session.add(
            DecisionCard(
                order_id=order.id,
                event_id=event.id,
                title="退票出现",
                price=180,
                quantity=2,
                deadline_at=now_utc() + timedelta(minutes=15),
            )
        )
        session.commit()

        session.delete(order)
        session.commit()
        assert session.scalars(select(DecisionCard)).all() == []


def test_monitor_event_event_id_unique(session_factory):
    with session_factory() as session:
        session.add(make_event(event_id="evt-dup"))
        session.commit()

        with pytest.raises(IntegrityError):
            session.add(make_event(event_id="evt-dup"))
            session.commit()
        session.rollback()
