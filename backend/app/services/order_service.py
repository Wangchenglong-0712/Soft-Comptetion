"""委托单服务：解析产物落库、生效、终止；一人一单约束在此落地。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.order_parser import ParsedOrderSpec
from app.engines.state_machine import transition
from app.enums import OrderStatus, ReceiptAction
from app.models import DelegationOrder
from app.services.clock import end_of_day, local_to_utc, shanghai_now
from app.services.receipt_service import record_receipt
from app.services.text import normalized_match

# 「一人一单」视为进行中的状态：草稿/蹲守/已触发/执行中
ACTIVE_STATUSES = (
    OrderStatus.DRAFT,
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
)


class DuplicateActiveOrderError(ValueError):
    """同用户对同目标已有进行中的委托单。"""


class OrderService:
    def __init__(self, session_factory: sessionmaker) -> None:
        self._session_factory = session_factory

    def create_from_spec(
        self, spec: ParsedOrderSpec, user_id: str = "u_demo"
    ) -> DelegationOrder:
        """解析产物落库（草稿）。spec.valid_until 应为 naive UTC，缺省给 7 天。"""
        with self._session_factory.begin() as session:
            # 一人一单：与监视引擎同一套目标匹配语义（归一化双向包含），
            # 且同目标不同日期视为合理需求（如 14 号没蹲到也蹲 15 号）
            duplicate = next(
                (
                    order
                    for order in session.scalars(
                        select(DelegationOrder).where(
                            DelegationOrder.user_id == user_id,
                            DelegationOrder.status.in_(ACTIVE_STATUSES),
                        )
                    )
                    if self._is_duplicate(order, spec)
                ),
                None,
            )
            if duplicate is not None:
                raise DuplicateActiveOrderError(
                    f"一人一单: 用户 {user_id} 对「{spec.target}」"
                    f"已有进行中的委托单 #{duplicate.id}（「{duplicate.target}」）"
                )

            valid_until = spec.valid_until or local_to_utc(
                end_of_day(shanghai_now().date() + timedelta(days=7))
            )
            order = DelegationOrder(
                user_id=user_id,
                target=spec.target,
                category=spec.category,
                conditions=dict(spec.conditions),
                quantity=spec.quantity or 1,
                budget_max=spec.budget_max,
                alternatives=list(spec.alternatives),
                valid_until=valid_until,
                status=OrderStatus.DRAFT,
            )
            session.add(order)
            session.flush()
            record_receipt(
                session,
                order.id,
                ReceiptAction.CREATED,
                {
                    "input": spec.raw_text,
                    "parse_mode": spec.parse_mode,
                    "follow_up_questions": spec.follow_up_questions,
                },
            )
        return order

    @staticmethod
    def _is_duplicate(existing: DelegationOrder, spec: ParsedOrderSpec) -> bool:
        """同目标（归一化双向包含）且日期不区分 → 视为重复。"""
        if not normalized_match(existing.target, spec.target):
            return False
        existing_date = (existing.conditions or {}).get("date")
        new_date = (spec.conditions or {}).get("date")
        if existing_date and new_date and existing_date != new_date:
            return False  # 同目标不同日期：合理蹲守需求
        return True

    def activate(self, order_id: int) -> DelegationOrder:
        """用户确认生效：DRAFT → WATCHING。"""
        with self._session_factory.begin() as session:
            order = self._require_order(session, order_id)
            transition(order, OrderStatus.WATCHING)
            record_receipt(session, order.id, ReceiptAction.ACTIVATED, {})
        return order

    def cancel(self, order_id: int) -> DelegationOrder:
        """用户终止委托。"""
        with self._session_factory.begin() as session:
            order = self._require_order(session, order_id)
            transition(order, OrderStatus.CANCELLED)
            record_receipt(session, order.id, ReceiptAction.CANCELLED, {})
        return order

    @staticmethod
    def _require_order(session, order_id: int) -> DelegationOrder:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise LookupError(f"委托单不存在: #{order_id}")
        return order
