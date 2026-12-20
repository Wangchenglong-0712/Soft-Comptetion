"""委托单状态机：长事务生命周期的唯一迁移入口（设计方案 §3.3）。

所有状态变更必须经过 transition()，保证：
  - 非法迁移立刻抛错，绝不静默漂移；
  - 迁移历史可结合回执表完整审计。

迁移表：
    DRAFT     -> WATCHING, CANCELLED
    WATCHING  -> TRIGGERED, EXPIRED, CANCELLED
    TRIGGERED -> EXECUTING, WATCHING, EXPIRED, CANCELLED
    EXECUTING -> AWAITING_PAYMENT, EXECUTED, WATCHING, CANCELLED
    AWAITING_PAYMENT -> EXECUTED, WATCHING, CANCELLED
    EXECUTED / EXPIRED / CANCELLED 为终态，不再迁移。

设计说明：
  - TRIGGERED -> WATCHING：用户拒绝或超时未确认，自动释放继续蹲守；
  - EXECUTING -> WATCHING：官方渠道下单失败，回到蹲守而不是报错误单；
  - EXECUTING -> AWAITING_PAYMENT：真实链接单已锁价，等用户去官方页面付款（不代付）；
  - AWAITING_PAYMENT -> EXECUTED：用户告知已付款；-> WATCHING：用户说没付继续盯；
  - 已成交（EXECUTED）不允许迁移到 CANCELLED——退改签属于官方渠道自身流程，
    不在本代理「终止委托」的语义内。
"""

from __future__ import annotations

from app.enums import OrderStatus
from app.models.delegation_order import DelegationOrder

_TRANSITIONS: dict[OrderStatus, frozenset[OrderStatus]] = {
    OrderStatus.DRAFT: frozenset({OrderStatus.WATCHING, OrderStatus.CANCELLED}),
    OrderStatus.WATCHING: frozenset(
        {OrderStatus.TRIGGERED, OrderStatus.EXPIRED, OrderStatus.CANCELLED}
    ),
    OrderStatus.TRIGGERED: frozenset(
        {
            OrderStatus.EXECUTING,
            OrderStatus.WATCHING,
            OrderStatus.EXPIRED,
            OrderStatus.CANCELLED,
        }
    ),
    OrderStatus.EXECUTING: frozenset(
        {
            OrderStatus.AWAITING_PAYMENT,
            OrderStatus.EXECUTED,
            OrderStatus.WATCHING,
            OrderStatus.CANCELLED,
        }
    ),
    OrderStatus.AWAITING_PAYMENT: frozenset(
        {OrderStatus.EXECUTED, OrderStatus.WATCHING, OrderStatus.CANCELLED}
    ),
    OrderStatus.EXECUTED: frozenset(),
    OrderStatus.EXPIRED: frozenset(),
    OrderStatus.CANCELLED: frozenset(),
}

TERMINAL_STATUSES: frozenset[OrderStatus] = frozenset(
    {OrderStatus.EXECUTED, OrderStatus.EXPIRED, OrderStatus.CANCELLED}
)


class InvalidTransitionError(ValueError):
    """非法状态迁移。"""

    def __init__(self, current: OrderStatus | None, target: OrderStatus) -> None:
        self.current = current
        self.target = target
        current_name = getattr(current, "value", current)
        target_name = getattr(target, "value", target)
        super().__init__(f"非法状态迁移: {current_name} -> {target_name}")


def allowed_transitions(status: OrderStatus) -> frozenset[OrderStatus]:
    """给定状态的全部合法后继。"""
    return _TRANSITIONS.get(status, frozenset())


def can_transition(status: OrderStatus, target: OrderStatus) -> bool:
    return target in allowed_transitions(status)


def transition(order: DelegationOrder, new_status: OrderStatus) -> DelegationOrder:
    """校验并执行迁移；非法即抛 InvalidTransitionError。"""
    if new_status not in allowed_transitions(order.status):
        raise InvalidTransitionError(order.status, new_status)
    order.status = new_status
    return order
