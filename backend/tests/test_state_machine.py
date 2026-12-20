"""委托单状态机测试：全迁移矩阵表驱动，杜绝非法漂移。"""

import pytest

from app.enums import OrderStatus
from app.engines.state_machine import (
    TERMINAL_STATUSES,
    InvalidTransitionError,
    allowed_transitions,
    can_transition,
    transition,
)
from factories import make_order

LEGAL = {
    (OrderStatus.DRAFT, OrderStatus.WATCHING),
    (OrderStatus.DRAFT, OrderStatus.CANCELLED),
    (OrderStatus.WATCHING, OrderStatus.TRIGGERED),
    (OrderStatus.WATCHING, OrderStatus.EXPIRED),
    (OrderStatus.WATCHING, OrderStatus.CANCELLED),
    (OrderStatus.TRIGGERED, OrderStatus.EXECUTING),
    (OrderStatus.TRIGGERED, OrderStatus.WATCHING),
    (OrderStatus.TRIGGERED, OrderStatus.EXPIRED),
    (OrderStatus.TRIGGERED, OrderStatus.CANCELLED),
    (OrderStatus.EXECUTING, OrderStatus.AWAITING_PAYMENT),
    (OrderStatus.EXECUTING, OrderStatus.EXECUTED),
    (OrderStatus.EXECUTING, OrderStatus.WATCHING),
    (OrderStatus.EXECUTING, OrderStatus.CANCELLED),
    (OrderStatus.AWAITING_PAYMENT, OrderStatus.EXECUTED),
    (OrderStatus.AWAITING_PAYMENT, OrderStatus.WATCHING),
    (OrderStatus.AWAITING_PAYMENT, OrderStatus.CANCELLED),
}

ALL_STATUSES = set(OrderStatus)
ALL_PAIRS = {(start, target) for start in ALL_STATUSES for target in ALL_STATUSES}


@pytest.mark.parametrize(
    ("start", "target"),
    sorted(LEGAL, key=lambda pair: (pair[0].value, pair[1].value)),
    ids=[f"{s.value}->{t.value}" for s, t in sorted(LEGAL, key=lambda pair: (pair[0].value, pair[1].value))],
)
def test_legal_transitions(start, target):
    order = make_order()
    order.status = start
    assert transition(order, target) is order
    assert order.status is target
    assert can_transition(start, target)


ILLEGAL = sorted(
    ALL_PAIRS - LEGAL - {(s, s) for s in ALL_STATUSES},
    key=lambda pair: (pair[0].value, pair[1].value),
)


@pytest.mark.parametrize(
    ("start", "target"),
    ILLEGAL,
    ids=[f"{s.value}->{t.value}" for s, t in ILLEGAL],
)
def test_illegal_transitions_raise(start, target):
    order = make_order()
    order.status = start
    with pytest.raises(InvalidTransitionError) as exc_info:
        transition(order, target)
    assert exc_info.value.current is start
    assert exc_info.value.target is target


@pytest.mark.parametrize(
    "terminal",
    sorted(TERMINAL_STATUSES, key=lambda status: status.value),
    ids=lambda status: f"terminal_{status.value}",
)
def test_terminal_statuses_are_locked(terminal):
    assert allowed_transitions(terminal) == frozenset()
    order = make_order()
    order.status = terminal
    for target in ALL_STATUSES - {terminal}:
        with pytest.raises(InvalidTransitionError):
            transition(order, target)


def test_full_happy_path_lifecycle():
    """DRAFT -> WATCHING -> TRIGGERED -> EXECUTING -> EXECUTED 全链路。"""
    order = make_order()
    for status in (
        OrderStatus.WATCHING,
        OrderStatus.TRIGGERED,
        OrderStatus.EXECUTING,
        OrderStatus.EXECUTED,
    ):
        transition(order, status)
        assert order.status is status
    # 成交为终态，任何进一步迁移都被拒绝
    with pytest.raises(InvalidTransitionError):
        transition(order, OrderStatus.WATCHING)


def test_rejected_card_returns_to_watching():
    """用户拒绝决策卡：自动释放回蹲守。"""
    order = make_order()
    order.status = OrderStatus.WATCHING
    transition(order, OrderStatus.TRIGGERED)
    transition(order, OrderStatus.WATCHING)
    assert order.status is OrderStatus.WATCHING


def test_execution_failure_returns_to_watching():
    """官方渠道执行失败：回到蹲守而非错误终态。"""
    order = make_order()
    order.status = OrderStatus.TRIGGERED
    transition(order, OrderStatus.EXECUTING)
    transition(order, OrderStatus.WATCHING)
    assert order.status is OrderStatus.WATCHING
