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

# 「一人一单」视为进行中的状态：草稿/蹲守/已触发/执行中/待付款
ACTIVE_STATUSES = (
    OrderStatus.DRAFT,
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
    OrderStatus.AWAITING_PAYMENT,
)

# 可被“一句话改单”修改的状态（成交/取消等终态不可改）
EDITABLE_STATUSES = (OrderStatus.DRAFT, OrderStatus.WATCHING)

# 可写入 conditions 的可编辑条件键
_EDITABLE_CONDITION_KEYS = {
    "date", "date_start", "date_end", "time_pref", "direct_only", "cabin",
    "airline", "flight_no", "route", "back_date", "back_route", "round_trip",
}


class DuplicateActiveOrderError(ValueError):
    """同用户对同目标已有进行中的委托单。"""


class OrderEditError(ValueError):
    """委托单当前状态不可修改 / 没听出要改什么。"""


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
    def _date_sig(cond: dict) -> tuple | None:
        """日期签名：单日 ("d", date) / 窗口 ("w", start, end)；无日期为 None。"""
        if cond.get("date"):
            return ("d", str(cond["date"]))
        if cond.get("date_start") and cond.get("date_end"):
            return ("w", str(cond["date_start"]), str(cond["date_end"]))
        return None

    @staticmethod
    def _is_duplicate(existing: DelegationOrder, spec: ParsedOrderSpec) -> bool:
        """同目标（归一化双向包含）且日期不区分 → 视为重复。"""
        if not normalized_match(existing.target, spec.target):
            return False
        a = OrderService._date_sig(existing.conditions or {})
        b = OrderService._date_sig(spec.conditions or {})
        if a is not None and b is not None and a != b:
            return False  # 同目标不同日期/窗口：合理蹲守需求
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
            # 待付款单被取消：清掉付款链接暂存
            order.payment_url = None
            order.payment_total = None
            order.payment_quantity = None
            record_receipt(session, order.id, ReceiptAction.CANCELLED, {})
        return order

    def update_order(
        self, order_id: int, patch: dict, *, text: str, parse_mode: str
    ) -> tuple[DelegationOrder, dict]:
        """一句话改单：把 patch 原地应用到委托单（不取消重建），返回 (订单, 变更明细)。

        允许改的状态：草稿 / 蹲守中；待确认卡或已成交、已取消不可改。
        变更明细形如 {"budget_max": [800, 700], "date": ["2027-02-14", "2027-02-16"]}。
        """
        with self._session_factory.begin() as session:
            order = self._require_order(session, order_id)
            if order.status not in EDITABLE_STATUSES:
                raise OrderEditError(
                    f"委托单当前是「{order.status.value}」状态，不能修改；"
                    "可以取消后重新下一单"
                )
            changes: dict[str, list] = {}

            if "quantity" in patch and patch["quantity"] is not None:
                new_qty = int(patch["quantity"])
                if new_qty <= 0:
                    raise OrderEditError("数量必须大于 0")
                if new_qty != order.quantity:
                    changes["quantity"] = [order.quantity, new_qty]
                    order.quantity = new_qty

            if "budget_max" in patch:
                new_budget = patch["budget_max"]
                if new_budget is not None:
                    new_budget = int(new_budget)
                    if new_budget <= 0:
                        raise OrderEditError("预算必须大于 0")
                if new_budget != order.budget_max:
                    changes["budget_max"] = [order.budget_max, new_budget]
                    order.budget_max = new_budget

            if "valid_until" in patch:
                raw = patch["valid_until"]
                if raw is None:
                    raise OrderEditError("有效期不能为空")
                try:
                    from datetime import datetime as _dt

                    new_valid = _dt.fromisoformat(str(raw))
                except ValueError as exc:
                    raise OrderEditError(f"有效期格式不对: {raw!r}") from exc
                changes["valid_until"] = [order.valid_until.isoformat(), new_valid.isoformat()]
                order.valid_until = new_valid

            conditions = dict(order.conditions or {})
            cond_changed = False
            for key, value in patch.items():
                if key not in _EDITABLE_CONDITION_KEYS:
                    continue
                old = conditions.get(key)
                if value is None:
                    if old is not None:
                        conditions.pop(key, None)
                        changes[key] = [old, None]
                        cond_changed = True
                else:
                    text_value = str(value)
                    if old != text_value:
                        conditions[key] = text_value
                        changes[key] = [old, text_value]
                        cond_changed = True
            if cond_changed:
                order.conditions = conditions

            if not changes:
                raise OrderEditError("没听出要改什么，换个说法试试（比如：预算改成 700、改到后天出发）")

            record_receipt(
                session,
                order.id,
                ReceiptAction.UPDATED,
                {
                    "source": "user_edit",
                    "input": text,
                    "parse_mode": parse_mode,
                    "changes": changes,
                },
            )
        return order, changes

    @staticmethod
    def _require_order(session, order_id: int) -> DelegationOrder:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise LookupError(f"委托单不存在: #{order_id}")
        return order
