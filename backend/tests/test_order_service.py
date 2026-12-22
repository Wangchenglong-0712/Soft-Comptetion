"""委托单服务测试：落库、一人一单、生效与终止。"""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.engines.order_parser import ParsedOrderSpec
from app.enums import OrderCategory, OrderStatus, ReceiptAction
from app.models import DelegationOrder, Receipt
from app.services.clock import now_utc
from app.services.order_service import DuplicateActiveOrderError, OrderService


@pytest.fixture()
def orders(session_factory) -> OrderService:
    return OrderService(session_factory)


def _spec(**overrides) -> ParsedOrderSpec:
    defaults = dict(
        target="梵高光影艺术展",
        category=OrderCategory.TICKET,
        quantity=2,
        budget_max=200,
        valid_until=datetime(2026, 12, 25, 15, 59, 59),  # naive UTC
        raw_text="帮我蹲周六的梵高光影艺术展退票，预算200，两张",
        parse_mode="rules",
    )
    defaults.update(overrides)
    return ParsedOrderSpec(**defaults)


def _actions(session_factory) -> list[ReceiptAction]:
    with session_factory() as session:
        rows = session.scalars(select(Receipt).order_by(Receipt.id)).all()
        return [r.action for r in rows]


def test_create_from_spec_writes_order_and_created_receipt(session_factory, orders):
    order = orders.create_from_spec(_spec())

    assert order.status is OrderStatus.DRAFT
    assert order.quantity == 2
    assert order.budget_max == 200
    assert order.valid_until == datetime(2026, 12, 25, 15, 59, 59)

    with session_factory() as session:
        receipt = session.scalars(select(Receipt)).one()
    assert receipt.action is ReceiptAction.CREATED
    assert receipt.detail["parse_mode"] == "rules"
    assert receipt.detail["input"].startswith("帮我蹲")


def test_one_order_per_user_and_target(session_factory, orders):
    orders.create_from_spec(_spec(), user_id="u_a")

    with pytest.raises(DuplicateActiveOrderError):
        orders.create_from_spec(_spec(), user_id="u_a")

    # 不同用户不受一人一单限制
    assert orders.create_from_spec(_spec(), user_id="u_b") is not None

    # 取消（退出 ACTIVE 状态）后可重建
    cancelled = orders.create_from_spec(_spec(target="海底捞·软件园店"), user_id="u_a")
    orders.cancel(cancelled.id)
    again = orders.create_from_spec(_spec(target="海底捞·软件园店"), user_id="u_a")
    assert again.status is OrderStatus.DRAFT


def test_one_order_per_target_blocks_reworded_duplicates(session_factory, orders):
    """一人一单防措辞绕过：换个说法蹲同一目标也要被拒（与监视匹配同一语义）。"""
    orders.create_from_spec(_spec(target="梵高光影艺术展"), user_id="u_a")

    with pytest.raises(DuplicateActiveOrderError):
        orders.create_from_spec(_spec(target="周六·梵高光影艺术展"), user_id="u_a")

    with pytest.raises(DuplicateActiveOrderError):
        orders.create_from_spec(_spec(target="梵高 光影艺术展"), user_id="u_a")

    # 不同目标不受影响
    assert orders.create_from_spec(_spec(target="莫奈特展"), user_id="u_a") is not None


def test_same_target_different_date_is_allowed(session_factory, orders):
    """机票聚焦语义：同用户蹲同航线不同日期是合理需求，不判重。"""
    orders.create_from_spec(
        _spec(
            target="MU5108 福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"flight_no": "MU5108", "route": "福州-成都", "date": "2027-02-14"},
        ),
        user_id="u_a",
    )
    # 同航线、15 号的航线兜底蹲守：允许
    order2 = orders.create_from_spec(
        _spec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-15"},
        ),
        user_id="u_a",
    )
    assert order2.status is OrderStatus.DRAFT
    # 但 14 号的同航线再来一单仍要被拒
    with pytest.raises(DuplicateActiveOrderError):
        orders.create_from_spec(
            _spec(
                target="福州-成都",
                category=OrderCategory.FLIGHT,
                conditions={"route": "福州-成都", "date": "2027-02-14"},
            ),
            user_id="u_a",
        )


def test_date_window_overlapping_single_day_is_duplicate(session_factory, orders):
    """同航线：日期窗口覆盖了已蹲的单日 → 视为重复，避免同一用户收到两份重复卡片。"""
    orders.create_from_spec(
        _spec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
        ),
        user_id="u_a",
    )
    with pytest.raises(DuplicateActiveOrderError):
        orders.create_from_spec(
            _spec(
                target="福州-成都",
                category=OrderCategory.FLIGHT,
                conditions={
                    "route": "福州-成都",
                    "date_start": "2027-02-13",
                    "date_end": "2027-02-16",
                },
            ),
            user_id="u_a",
        )
    # 不覆盖单日的窗口仍可各蹲
    window = orders.create_from_spec(
        _spec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={
                "route": "福州-成都",
                "date_start": "2027-02-20",
                "date_end": "2027-02-25",
            },
        ),
        user_id="u_a",
    )
    assert window.status is OrderStatus.DRAFT


def test_roundtrip_and_oneway_same_date_can_coexist(session_factory, orders):
    """单程与同日往返是不同需求：不应被一人一单误判为重复。"""
    orders.create_from_spec(
        _spec(
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
        ),
        user_id="u_a",
    )
    rt = orders.create_from_spec(
        _spec(
            target="福州-成都 往返",
            category=OrderCategory.FLIGHT,
            conditions={
                "route": "福州-成都",
                "date": "2027-02-14",
                "round_trip": "1",
                "back_route": "成都-福州",
                "back_date": "2027-02-21",
            },
        ),
        user_id="u_a",
    )
    assert rt.status is OrderStatus.DRAFT


def test_activate_and_cancel_transitions_with_receipts(session_factory, orders):
    order = orders.create_from_spec(_spec())

    orders.activate(order.id)
    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.WATCHING
    assert _actions(session_factory) == [ReceiptAction.CREATED, ReceiptAction.ACTIVATED]

    orders.cancel(order.id)
    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.CANCELLED
    assert _actions(session_factory) == [
        ReceiptAction.CREATED,
        ReceiptAction.ACTIVATED,
        ReceiptAction.CANCELLED,
    ]


def test_defaults_for_missing_quantity_and_validity(session_factory, orders):
    order = orders.create_from_spec(_spec(quantity=None, valid_until=None))

    assert order.quantity == 1
    assert order.valid_until > now_utc()  # 缺省有效期至少 7 天
    from datetime import timedelta

    assert order.valid_until < now_utc() + timedelta(days=8)


def test_activate_missing_order_raises(session_factory, orders):
    with pytest.raises(LookupError):
        orders.activate(999)
