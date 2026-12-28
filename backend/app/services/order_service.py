"""委托单服务：解析产物落库、生效、终止；一人一单约束在此落地。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.engines.order_parser import ParsedOrderSpec
from app.engines.state_machine import transition
from app.enums import OrderCategory, OrderStatus, ReceiptAction
from app.models import DelegationOrder
from app.services.clock import end_of_day, local_to_utc, now_utc, shanghai_now
from app.services.receipt_service import record_receipt
from app.services.order_validation import validate_flight_conditions
from app.services.text import normalized_match
from app.services.trip_legs import passenger_seats_from_conditions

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
    "arrive_before", "max_duration_hours", "quiet_start", "quiet_end", "notify_external",
    "back_date_start", "back_date_end", "legs", "min_checked_baggage_kg",
    "refundable", "changeable", "adults", "children", "infants", "budget_scope",
    "priority", "fare_tier",
}


class DuplicateActiveOrderError(ValueError):
    """同用户对同目标已有进行中的委托单。"""


class OrderEditError(ValueError):
    """委托单当前状态不可修改 / 没听出要改什么。"""


class OrderService:
    def __init__(self, session_factory: sessionmaker) -> None:
        self._session_factory = session_factory

    def create_from_spec(
        self, spec: ParsedOrderSpec, user_id: str = "u_demo", *, ai_autonomy: str = "advise"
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

            effective_quantity = spec.quantity or 1
            if spec.category is OrderCategory.FLIGHT:
                seats = passenger_seats_from_conditions(spec.conditions)
                if seats is not None:
                    effective_quantity = seats
            valid_until = spec.valid_until or local_to_utc(
                end_of_day(shanghai_now().date() + timedelta(days=7))
            )
            order = DelegationOrder(
                user_id=user_id,
                target=spec.target,
                category=spec.category,
                conditions=dict(spec.conditions),
                quantity=effective_quantity,
                budget_max=spec.budget_max,
                alternatives=list(spec.alternatives),
                valid_until=valid_until,
                status=OrderStatus.DRAFT,
                ai_autonomy=ai_autonomy if ai_autonomy in ("advise", "assist") else "advise",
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
        """行程签名：多程 / 往返 / 窗口 / 单日；无日期为 None。"""
        cond = cond or {}
        raw_legs = cond.get("legs")
        if isinstance(raw_legs, list) and len(raw_legs) >= 2:
            sig = []
            for item in raw_legs:
                if not isinstance(item, dict):
                    continue
                sig.append(
                    (
                        str(item.get("route") or ""),
                        str(item.get("date") or ""),
                        str(item.get("date_start") or ""),
                        str(item.get("date_end") or ""),
                    )
                )
            return ("legs", tuple(sig)) if sig else None
        if str(cond.get("round_trip") or "") == "1":
            out_sig = (
                str(cond.get("date") or "")
                or f"{cond.get('date_start') or ''}~{cond.get('date_end') or ''}"
            )
            back_sig = (
                str(cond.get("back_date") or "")
                or f"{cond.get('back_date_start') or ''}~{cond.get('back_date_end') or ''}"
            )
            return ("rt", out_sig, back_sig)
        if cond.get("date"):
            return ("d", str(cond["date"]))
        if cond.get("date_start") and cond.get("date_end"):
            return ("w", str(cond["date_start"]), str(cond["date_end"]))
        return None

    @staticmethod
    def _date_sig_overlaps(a: tuple | None, b: tuple | None) -> bool:
        """两张委托日期是否重叠：单日落在窗口内也算重复（堵住「单日+覆盖它的窗口」双蹲漏洞）。"""
        if a is None or b is None:
            return a is None and b is None
        if a[0] == "legs" or b[0] == "legs":
            return a == b
        if a[0] == "rt" or b[0] == "rt":
            return a == b  # 往返按完整去/回日期（或窗口）判重
        if a[0] == "d" and b[0] == "w":
            return b[1] <= a[1] <= b[2]
        if a[0] == "w" and b[0] == "d":
            return a[1] <= b[1] <= a[2]
        if a[0] == "d" and b[0] == "d":
            return a[1] == b[1]
        if a[0] == "w" and b[0] == "w":
            return a[1] <= b[2] and b[1] <= a[2]
        return False

    @staticmethod
    def _is_duplicate(existing: DelegationOrder, spec: ParsedOrderSpec) -> bool:
        """同目标（归一化双向包含）且日期形态重叠 → 视为重复。"""
        if not normalized_match(existing.target, spec.target):
            return False
        a = OrderService._date_sig(existing.conditions or {})
        b = OrderService._date_sig(spec.conditions or {})
        return OrderService._date_sig_overlaps(a, b)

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
            # 待付款单被取消：清掉付款链接与超时暂存
            order.payment_url = None
            order.payment_total = None
            order.payment_quantity = None
            order.payment_leg = None
            order.payment_deadline_at = None
            order.payment_monitor_state = None
            order.payment_warned_at = None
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
                    new_valid = datetime.fromisoformat(str(raw))
                except ValueError as exc:
                    raise OrderEditError(f"有效期格式不对: {raw!r}") from exc
                if new_valid.tzinfo is not None:
                    # 带时区的时间统一归一化为 naive UTC，避免后续与库内时间相减时报错
                    new_valid = new_valid.astimezone(timezone.utc).replace(tzinfo=None)
                if new_valid <= now_utc():
                    raise OrderEditError("有效期必须晚于当前时间")
                if new_valid != order.valid_until:
                    changes["valid_until"] = [order.valid_until.isoformat(), new_valid.isoformat()]
                    order.valid_until = new_valid

            # 日期语义互斥：单日(date) 与日期窗口(date_start+date_end) 不能同时残留，
            # 否则监视引擎和真实巡检会按不同日期口径理解同一张单。
            patch = dict(patch)
            patch_has_single = patch.get("date") not in (None, "")
            patch_has_window = bool(patch.get("date_start")) and bool(patch.get("date_end"))
            if patch_has_single and "date_start" not in patch and "date_end" not in patch:
                for stale in ("date_start", "date_end"):
                    patch.setdefault(stale, None)
            elif patch_has_window and "date" not in patch:
                patch["date"] = None

            conditions = dict(order.conditions or {})
            cond_changed = False
            for key, value in patch.items():
                if key not in _EDITABLE_CONDITION_KEYS:
                    continue
                old = conditions.get(key)
                if key == "legs":
                    if value is None:
                        if old is not None:
                            conditions.pop(key, None)
                            changes[key] = [old, None]
                            cond_changed = True
                    elif old != value:
                        conditions[key] = value
                        changes[key] = [old, value]
                        cond_changed = True
                    continue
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

            if order.category.value == "flight":
                try:
                    order.conditions = validate_flight_conditions(
                        order.conditions or {}, today=shanghai_now().date()
                    )
                except ValueError as exc:
                    raise OrderEditError(str(exc)) from exc
                seats = passenger_seats_from_conditions(order.conditions)
                if seats is not None and seats != order.quantity:
                    changes["quantity"] = [order.quantity, seats]
                    order.quantity = seats

            # 改单后重新校验「一人一单」：不能改成与同用户另一张进行中委托单相同的目标 + 日期
            spec_like = ParsedOrderSpec(
                target=order.target,
                category=order.category,
                conditions=dict(order.conditions or {}),
            )
            others = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.user_id == order.user_id,
                    DelegationOrder.status.in_(ACTIVE_STATUSES),
                    DelegationOrder.id != order.id,
                )
            ).all()
            duplicate = next((o for o in others if self._is_duplicate(o, spec_like)), None)
            if duplicate is not None:
                raise OrderEditError(
                    f"一人一单: 改成这样会和你的另一张委托单 #{duplicate.id}"
                    f"（「{duplicate.target}」）重复，原委托单保持不变"
                )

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
