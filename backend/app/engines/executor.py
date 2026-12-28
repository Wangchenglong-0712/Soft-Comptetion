"""执行器：用户一键确认后，只走官方渠道完成预订（设计方案 §4.2）。

关键设计：
- 执行以**事件 payload**为准（场次/日期/航班号），不是委托单的模糊目标；
- 部分成交：自动更新委托单数量，回蹲守剩余（"只剩一张"演示的核心逻辑）；
- 官方渠道库存不足：委托单回蹲守、卡片作废，写 EXECUTION_FAILED 回执，绝不打死单。
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta

from sqlalchemy.orm import sessionmaker

from app.engines.state_machine import transition
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import DecisionCard, DelegationOrder, MonitorEvent
from app.mock.base import BookingResult, MockServiceBase, MockSoldOutError
from app.services.clock import now_utc
from app.services.live_mode import is_live_only
from app.services.receipt_service import record_receipt
from app.services.trip_legs import (
    add_leg_payment,
    all_legs_fulfilled,
    leg_for_event,
    leg_remaining,
    uses_leg_progress,
)

logger = logging.getLogger(__name__)
# 官方订单号回填格式：6–32 位字母/数字/短横线（不做真实性断言，仅防明显误填）
PAYMENT_ORDER_NO_RE = re.compile(r"^[A-Za-z0-9-]{6,32}$")
_PAYMENT_ORDER_NO_RE = PAYMENT_ORDER_NO_RE


class ExecutionError(RuntimeError):
    """执行失败或状态不满足（卡片已处理/超时/状态不对/官方渠道售罄）。"""


class Executor:
    def __init__(
        self,
        session_factory: sessionmaker,
        services: dict[OrderCategory, MockServiceBase],
        *,
        now_fn=None,
        payment_timeout_minutes: int = 60,
    ) -> None:
        self._session_factory = session_factory
        self._services = services
        self._now_fn = now_fn or now_utc
        self._payment_timeout_minutes = max(5, int(payment_timeout_minutes))

    def confirm_card(self, card_id: int) -> tuple[DecisionCard, DelegationOrder, dict]:
        """一键确认：官方渠道下单；部分成交自动回蹲剩余。

        失败路径（类别不支持/官方售罄）也必须提交"回蹲守 + 失败回执"，
        然后在事务外抛 ExecutionError——审计留痕不能被回滚。
        """
        failure: ExecutionError | None = None
        booking_dict: dict = {}
        with self._session_factory.begin() as session:
            card, order = self._load_card_and_order(session, card_id)
            if card.status is not CardStatus.PENDING:
                raise ExecutionError(f"决策卡已处理过: {card.status.value}")
            if order.status is not OrderStatus.TRIGGERED:
                raise ExecutionError(f"委托单当前状态不允许执行: {order.status.value}")
            # 30 秒清扫周期内的空档：deadline 已过的卡片不允许确认
            if self._now_fn() > card.deadline_at:
                raise ExecutionError(
                    "确认窗口已过，卡片失效（系统会自动释放并继续蹲守）"
                )

            event_row = session.get(MonitorEvent, card.event_id)
            payload = event_row.payload or {}

            card.status = CardStatus.CONFIRMED
            transition(order, OrderStatus.EXECUTING)
            record_receipt(
                session, order.id, ReceiptAction.CONFIRMED, {"card_id": card.id}
            )

            service = self._services.get(order.category)
            # 真实源（飞猪 FlyAI）：官方链接下单模式——AI 只锁定意向价，
            # 用户去官方页面付款，确认后订单进入「待付款」（AI 绝不代付）
            booking_url = str(payload.get("booking_url") or "")
            live_only = is_live_only(order)
            leg = leg_for_event(order, payload)
            if booking_url:
                breakdown = card.passenger_breakdown if isinstance(card.passenger_breakdown, dict) else None
                total = (
                    int(breakdown.get("total_price"))
                    if breakdown and breakdown.get("total_price")
                    else card.price * card.quantity
                )
                order.payment_url = booking_url
                order.payment_total = total
                order.payment_quantity = card.quantity
                order.payment_leg = leg
                order.payment_deadline_at = self._now_fn() + timedelta(
                    minutes=self._payment_timeout_minutes
                )
                order.payment_monitor_state = None
                order.payment_warned_at = None
                transition(order, OrderStatus.AWAITING_PAYMENT)
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.PRICE_LOCKED,
                    {
                        "card_id": card.id,
                        "mode": "booking_link",
                        "booking_url": booking_url,
                        "flight_no": payload.get("flight_no"),
                        "price": card.price,
                        "quantity": card.quantity,
                        "total_price": total,
                        "leg": leg,
                        "payment_deadline_at": order.payment_deadline_at.isoformat(),
                        "note": "AI 已锁定意向价，请到飞猪官方页面付款（AI 不代付）",
                    },
                )
                booking_dict = {
                    "mode": "booking_link",
                    "url": booking_url,
                    "order_no": f"LOCK-{card.id}",
                    "unit_price": card.price,
                    "quantity": card.quantity,
                    "total_price": total,
                    "leg": leg,
                    "payment_deadline_at": order.payment_deadline_at.isoformat(),
                }
            elif live_only:
                # 真实模式绝不降级到 Mock 模拟下单：缺少官方链接时回蹲守并留失败回执
                transition(order, OrderStatus.WATCHING)
                card.status = CardStatus.EXPIRED
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.EXECUTION_FAILED,
                    {
                        "card_id": card.id,
                        "reason": "真实航班缺少飞猪官方预订链接，已回蹲守（不会用演示订单代替）",
                    },
                )
                failure = ExecutionError(
                    "真实航班缺少飞猪官方预订链接，已回蹲守（不会用演示订单代替）"
                )
            elif service is None:
                transition(order, OrderStatus.WATCHING)
                card.status = CardStatus.EXPIRED
                record_receipt(
                    session,
                    order.id,
                    ReceiptAction.EXECUTION_FAILED,
                    {"card_id": card.id, "reason": f"该类别暂不支持自动执行: {order.category.value}"},
                )
                failure = ExecutionError(f"该类别暂不支持自动执行: {order.category.value}")
            else:
                try:
                    booking = self._book(service, order.category, payload, card.quantity)
                except MockSoldOutError as exc:
                    transition(order, OrderStatus.WATCHING)
                    card.status = CardStatus.EXPIRED
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.EXECUTION_FAILED,
                        {"card_id": card.id, "reason": str(exc)},
                    )
                    failure = ExecutionError(f"官方渠道执行失败，已回蹲守: {exc}")
                else:
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.EXECUTED,
                        {
                            "card_id": card.id,
                            "order_no": booking.order_no,
                            "unit_price": booking.unit_price,
                            "quantity": booking.quantity,
                            "total_price": booking.total_price,
                        },
                    )
                    booking_dict = _booking_out(booking)
                    if uses_leg_progress(order):
                        add_leg_payment(order, leg, card.quantity)
                        remaining = leg_remaining(order, leg)
                        if remaining > 0:
                            record_receipt(
                                session,
                                order.id,
                                ReceiptAction.UPDATED,
                                {
                                    "leg": leg,
                                    "quantity_before": order.quantity,
                                    "quantity_after": remaining,
                                    "reason": "部分接受，继续蹲守本程剩余",
                                },
                            )
                            transition(order, OrderStatus.WATCHING)
                        elif all_legs_fulfilled(order):
                            order.quantity = 0
                            transition(order, OrderStatus.EXECUTED)
                        else:
                            transition(order, OrderStatus.WATCHING)
                    else:
                        remaining = order.quantity - card.quantity
                        if remaining > 0:
                            record_receipt(
                                session,
                                order.id,
                                ReceiptAction.UPDATED,
                                {
                                    "quantity_before": order.quantity,
                                    "quantity_after": remaining,
                                    "reason": "部分接受，继续蹲守剩余",
                                },
                            )
                            order.quantity = remaining
                            transition(order, OrderStatus.WATCHING)
                        else:
                            order.quantity = remaining  # 剩余需求清零
                            transition(order, OrderStatus.EXECUTED)
        if failure is not None:
            raise failure
        return card, order, booking_dict

    def reject_card(self, card_id: int) -> tuple[DecisionCard, DelegationOrder]:
        """用户拒绝：卡片作废，委托单回蹲守继续等。"""
        with self._session_factory.begin() as session:
            card, order = self._load_card_and_order(session, card_id)
            if card.status is not CardStatus.PENDING:
                raise ExecutionError(f"决策卡已处理过: {card.status.value}")
            if order.status is not OrderStatus.TRIGGERED:
                raise ExecutionError(f"委托单当前状态不允许执行: {order.status.value}")

            card.status = CardStatus.REJECTED
            transition(order, OrderStatus.WATCHING)
            record_receipt(
                session,
                order.id,
                ReceiptAction.REJECTED,
                {"card_id": card.id, "reason": "用户拒绝，继续蹲守"},
            )
        return card, order

    # ---------- 付款闭环（真实链接单：待付款 → 已付款 / 没付继续盯） ----------

    def confirm_payment(
        self,
        order_id: int,
        *,
        external_order_no: str | None = None,
        paid_amount: int | None = None,
        ai_verification: dict | None = None,
    ) -> tuple[DelegationOrder, bool]:
        """用户点“我已付款”：待付款 → 已订好（或部分锁价 → 继续蹲剩余）。

        external_order_no：用户在飞猪官方页面完成付款后回填的真实订单号（可选）；
        paid_amount：用户实际支付金额（可选；允许与锁定价不同，回执会记录差异；
        行情变化时以官方页面实付为准，不能因锁价过期拒绝用户回填）；
        回执写入结构化 payment_proof（单号格式校验 / 金额一致性 / 验证等级）形成可核验支付回执。
        """
        with self._session_factory.begin() as session:
            order = self._require_order(session, order_id)
            if order.status is not OrderStatus.AWAITING_PAYMENT:
                raise ExecutionError(f"委托单当前不是待付款状态: {order.status.value}")
            if order.payment_deadline_at is not None and self._now_fn() > order.payment_deadline_at:
                raise ExecutionError("待付款已超时，系统将自动释放回蹲守，请重新等待新报价")
            locked_qty = int(order.payment_quantity or 0)
            if locked_qty <= 0 or order.payment_total is None:
                raise ExecutionError("待付款状态异常（缺少锁价数量/金额），请取消后重新蹲守")
            if order.payment_url is not None and not str(order.payment_url).startswith(("http://", "https://")):
                raise ExecutionError("待付款状态异常（官方购买链接无效），请取消后重新蹲守")
            total = order.payment_total
            leg = order.payment_leg
            carrier_order_no = (external_order_no or "").strip() or None
            if carrier_order_no is not None and not _PAYMENT_ORDER_NO_RE.match(carrier_order_no):
                raise ExecutionError(
                    "回填订单号格式不正确：需为 6–32 位字母/数字/短横线（以飞猪官方页面展示为准）"
                )
            paid_int = int(paid_amount) if paid_amount is not None else None
            amount_matches = None if paid_int is None else (paid_int == int(total))
            price_changed = amount_matches is False
            variance = (paid_int - int(total)) if paid_int is not None else None
            if carrier_order_no and amount_matches:
                verification = "order_no_and_amount"
            elif carrier_order_no and price_changed:
                verification = "order_no_amount_mismatch"
            elif carrier_order_no:
                verification = "order_no_format"
            elif amount_matches:
                verification = "amount_only"
            elif price_changed:
                verification = "amount_mismatch"
            else:
                verification = "unverified"
            payment_proof = {
                "order_no": carrier_order_no,
                "order_no_format_valid": bool(carrier_order_no),
                "paid_amount": paid_int,
                "locked_total": int(total),
                "amount_matches": amount_matches,
                "price_changed": price_changed,
                "variance": variance,
                "verification": verification,
                "note": (
                    "实付金额与锁定价不同，已按实际支付金额记录差异（以飞猪官方订单页为准；"
                    "AI 不代付）"
                    if price_changed
                    else "单号仅做格式与金额一致性校验，最终以飞猪官方订单页为准；AI 不代付"
                ),
            }
            if ai_verification is not None:
                payment_proof["ai_verification"] = ai_verification
                payment_proof["note"] = (
                    "单号与金额已做规则一致性校验，并附带 AI 付款截图核验辅助（仅提取与比对，不代付）；"
                    "最终以飞猪官方订单页为准"
                )
            order.payment_url = None
            order.payment_total = None
            order.payment_quantity = None
            order.payment_leg = None
            order.payment_deadline_at = None
            order.payment_monitor_state = None
            order.payment_warned_at = None
            record_receipt(
                session,
                order.id,
                ReceiptAction.PAYMENT_CONFIRMED,
                {
                    "quantity": locked_qty,
                    "total_price": total,
                    "order_no": carrier_order_no,
                    "paid_amount": paid_int,
                    "price_changed": price_changed,
                    "variance": variance,
                    "verification": verification,
                    "payment_proof": payment_proof,
                    "channel": "fliggy_official",
                    **(
                        {"ai_invocation_id": ai_verification.get("invocation_id")}
                        if ai_verification is not None and ai_verification.get("invocation_id")
                        else {}
                    ),
                    **({"leg": leg} if leg else {}),
                },
            )
            if uses_leg_progress(order):
                add_leg_payment(order, leg, locked_qty)
                remaining_current = leg_remaining(order, leg)
                if remaining_current > 0:
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.UPDATED,
                        {
                            "leg": leg,
                            "quantity_before": order.quantity,
                            "quantity_after": remaining_current,
                            "reason": "已付款部分，继续蹲守本程剩余",
                        },
                    )
                    self._clear_notify_dedupe(order)
                if all_legs_fulfilled(order):
                    order.quantity = 0
                    transition(order, OrderStatus.EXECUTED)
                    done = True
                else:
                    transition(order, OrderStatus.WATCHING)
                    done = False
            else:
                remaining = order.quantity - locked_qty
                if remaining > 0:
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.UPDATED,
                        {
                            "quantity_before": order.quantity,
                            "quantity_after": remaining,
                            "reason": "已付款这一单，继续蹲守剩余",
                        },
                    )
                    order.quantity = remaining
                    # 继续蹲剩余：清掉“上次通知价”，同价出现也会再提醒
                    self._clear_notify_dedupe(order)
                    transition(order, OrderStatus.WATCHING)
                    done = False
                else:
                    order.quantity = 0
                    transition(order, OrderStatus.EXECUTED)
                    done = True
        return order, done

    def abandon_payment(self, order_id: int) -> DelegationOrder:
        """用户点“没付，继续盯”：待付款 → 回蹲守，并清掉防重价以便同价再次提醒。"""
        with self._session_factory.begin() as session:
            order = self._require_order(session, order_id)
            if order.status is not OrderStatus.AWAITING_PAYMENT:
                raise ExecutionError(f"委托单当前不是待付款状态: {order.status.value}")
            order.payment_url = None
            order.payment_total = None
            order.payment_quantity = None
            order.payment_leg = None
            order.payment_deadline_at = None
            order.payment_monitor_state = None
            order.payment_warned_at = None
            self._clear_notify_dedupe(order)
            record_receipt(
                session,
                order.id,
                ReceiptAction.PAYMENT_ABANDONED,
                {"reason": "没付款，回蹲守继续盯"},
            )
            transition(order, OrderStatus.WATCHING)
        return order

    @staticmethod
    def _clear_notify_dedupe(order: DelegationOrder) -> None:
        order.last_notified_price = None
        order.last_notified_leg = None
        order.last_notified_at = None
        order.last_notified_date = None
        order.last_notified_flight = None

    @staticmethod
    def _require_order(session, order_id: int) -> DelegationOrder:
        order = session.get(DelegationOrder, order_id)
        if order is None:
            raise LookupError(f"委托单不存在: #{order_id}")
        return order

    @staticmethod
    def _load_card_and_order(
        session, card_id: int
    ) -> tuple[DecisionCard, DelegationOrder]:
        card = session.get(DecisionCard, card_id)
        if card is None:
            raise LookupError(f"决策卡不存在: #{card_id}")
        order = session.get(DelegationOrder, card.order_id)
        if order is None:
            raise LookupError(f"委托单不存在: #{card.order_id}")
        return card, order

    @staticmethod
    def _book(
        service: MockServiceBase,
        category: OrderCategory,
        payload: dict,
        quantity: int,
    ) -> BookingResult:
        if category is OrderCategory.TICKET:
            return service.book(payload["target"], payload["date"], quantity)
        if category is OrderCategory.RESTAURANT:
            return service.book_table(
                payload["restaurant"], payload["date"], payload["time_slot"], quantity
            )
        return service.book_flight(payload["flight_no"], payload["date"], quantity)


def _booking_out(booking: BookingResult) -> dict:
    return {
        "order_no": booking.order_no,
        "unit_price": booking.unit_price,
        "quantity": booking.quantity,
        "total_price": booking.total_price,
    }
