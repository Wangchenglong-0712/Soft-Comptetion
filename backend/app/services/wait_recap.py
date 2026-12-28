"""等待成绩单：把用户已经发生的“等待”汇总成可核对的成绩单（只读，零云端调用）。

口径（诚实、可复核）：
- 守候时长：首次激活（或创建）到终态更新时间（未结束则到当前时间）；
- 巡检轮次：`order_poll_diagnostics` 中该委托的真实巡检轮次数；
- 决策卡：按下发/确认/拒绝/过期/待确认计数，确认率 = 确认 /（确认+拒绝+过期）；
- 实付金额：`PAYMENT_CONFIRMED` 回执中的实付金额（未回填则按当时锁价 `total_price`）；
- 参考价/节省金额：仅对机票委托，取激活后同航线同日期（或日期窗口）最早一条真实价格快照
  `flight_price_snapshots.min_price` 作为“首次观察价”（单价），
  节省金额 = 首次观察价 × 已付款张数 − 实付金额；
  没有快照/没有付款/非机票委托不计算节省金额（返回 null），绝不编造。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import date as date_cls, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightPriceSnapshot,
    OrderPollDiagnostic,
    Receipt,
)
from app.services.clock import now_utc, utc_to_local

ACTIVE_STATUSES = {
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
    OrderStatus.AWAITING_PAYMENT,
}
TERMINAL_STATUSES = {
    OrderStatus.EXECUTED,
    OrderStatus.CANCELLED,
    OrderStatus.EXPIRED,
}

DISCLAIMER = (
    "等待成绩单为本地记录汇总：节省金额按“首次观察到的同航线同日期最低含税估价 × 实付张数 − 实付金额”估算，"
    "无历史快照或未付款的委托不参与节省统计；实际价格、退改与付款以飞猪官方订单页为准。"
)


def _to_int(value: object) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _iso_local(value: datetime | None) -> str | None:
    if value is None:
        return None
    return utc_to_local(value).strftime("%Y-%m-%d %H:%M")


def _order_dates(conditions: dict) -> list[str]:
    """提取委托的主程日期集合（单个日期或窗口最多展开 14 天；不混入回程日期）。"""
    dates: list[str] = []
    single = str(conditions.get("date") or "").strip()
    if single:
        dates.append(single)
    start = str(conditions.get("date_start") or "").strip()
    end = str(conditions.get("date_end") or "").strip()
    if start and end:
        try:
            d0 = date_cls.fromisoformat(start)
            d1 = date_cls.fromisoformat(end)
        except ValueError:
            d0 = d1 = None
        if d0 is not None and d1 is not None and d0 <= d1:
            cursor = d0
            for _ in range(14):
                if cursor > d1:
                    break
                dates.append(cursor.isoformat())
                cursor += timedelta(days=1)
    return list(dict.fromkeys(dates))


def _order_route(conditions: dict) -> str:
    route = str(conditions.get("route") or "").strip()
    if route:
        return route
    legs = conditions.get("legs")
    if isinstance(legs, list) and legs and isinstance(legs[0], dict):
        first = legs[0]
        origin = str(first.get("origin") or "").strip()
        destination = str(first.get("destination") or "").strip()
        if origin and destination:
            return f"{origin}-{destination}"
    return ""


def build_wait_recap(
    session_factory: sessionmaker,
    user_id: str,
    *,
    now: datetime | None = None,
    price_basis: str = "final",
    limit: int = 50,
) -> dict:
    """汇总用户等待成绩单（只读查询；不写库、不调用外部服务）。"""
    current = now or now_utc()
    limit = max(1, min(int(limit), 100))
    with session_factory() as session:
        orders = list(
            session.scalars(
                select(DelegationOrder)
                .where(DelegationOrder.user_id == user_id)
                .order_by(DelegationOrder.id.desc())
            ).all()
        )
        order_ids = [order.id for order in orders]
        cards_by_order: dict[int, dict[str, int]] = defaultdict(
            lambda: {
                "total": 0,
                "pending": 0,
                "confirmed": 0,
                "rejected": 0,
                "expired": 0,
            }
        )
        polls_by_order: dict[int, int] = defaultdict(int)
        receipts: list[Receipt] = []
        snapshots_by_route: dict[str, list[FlightPriceSnapshot]] = defaultdict(list)
        if order_ids:
            rows = session.execute(
                select(DecisionCard.order_id, DecisionCard.status, func.count())
                .where(DecisionCard.order_id.in_(order_ids))
                .group_by(DecisionCard.order_id, DecisionCard.status)
            ).all()
            for order_id, status, count in rows:
                key = status.value if isinstance(status, CardStatus) else str(status)
                bucket = cards_by_order[int(order_id)]
                bucket["total"] += int(count or 0)
                bucket[key] = bucket.get(key, 0) + int(count or 0)
            poll_rows = session.execute(
                select(OrderPollDiagnostic.order_id, func.count())
                .where(OrderPollDiagnostic.order_id.in_(order_ids))
                .group_by(OrderPollDiagnostic.order_id)
            ).all()
            for order_id, count in poll_rows:
                polls_by_order[int(order_id)] = int(count or 0)
            receipts = list(
                session.scalars(
                    select(Receipt)
                    .where(Receipt.order_id.in_(order_ids))
                    .order_by(Receipt.id.asc())
                ).all()
            )
            routes = {
                _order_route(dict(order.conditions or {}))
                for order in orders
                if order.category is OrderCategory.FLIGHT
            }
            routes.discard("")
            if routes:
                snapshots = list(
                    session.scalars(
                        select(FlightPriceSnapshot)
                        .where(
                            FlightPriceSnapshot.route.in_(routes),
                            FlightPriceSnapshot.price_basis == price_basis,
                        )
                        .order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
                    ).all()
                )
                for snap in snapshots:
                    snapshots_by_route[snap.route].append(snap)

    activated_at: dict[int, datetime] = {}
    payments_by_order: dict[int, list[dict]] = defaultdict(list)
    notified_by_order: dict[int, int] = defaultdict(int)
    for receipt in receipts:
        if receipt.order_id is None:
            continue
        oid = int(receipt.order_id)
        if receipt.action is ReceiptAction.ACTIVATED and oid not in activated_at:
            activated_at[oid] = receipt.created_at
        elif receipt.action is ReceiptAction.NOTIFIED:
            notified_by_order[oid] += 1
        elif receipt.action is ReceiptAction.PAYMENT_CONFIRMED:
            detail = dict(receipt.detail or {})
            quantity = max(0, _to_int(detail.get("quantity")) or 0)
            locked_total = max(0, _to_int(detail.get("total_price")) or 0)
            paid_amount = _to_int(detail.get("paid_amount"))
            actual_total = paid_amount if paid_amount is not None else locked_total
            payments_by_order[oid].append(
                {
                    "quantity": quantity,
                    "locked_total": locked_total,
                    "paid_amount": paid_amount,
                    "actual_total": max(0, int(actual_total)),
                    "price_changed": bool(detail.get("price_changed")),
                    "confirmed_at": receipt.created_at,
                }
            )

    items: list[dict] = []
    totals = {
        "orders_total": len(orders),
        "active_orders": 0,
        "executed_orders": 0,
        "cancelled_orders": 0,
        "expired_orders": 0,
        "paid_orders": 0,
        "cards_total": 0,
        "cards_confirmed": 0,
        "cards_rejected": 0,
        "cards_expired": 0,
        "cards_pending": 0,
        "polls_total": 0,
        "notified_total": 0,
        "paid_total": 0,
        "wait_hours_total": 0.0,
        "reference_priced_orders": 0,
        "saving_orders": 0,
        "saved_total": 0,
        "overpaid_total": 0,
        "net_saved_total": 0,
    }
    for order in orders:
        conditions = dict(order.conditions or {})
        route = _order_route(conditions)
        dates = _order_dates(conditions)
        start = activated_at.get(order.id) or order.created_at
        terminal = order.status in TERMINAL_STATUSES
        end = order.updated_at if terminal and order.updated_at and order.updated_at >= start else current
        wait_hours = round(max(0.0, (end - start).total_seconds()) / 3600.0, 2)
        cards = dict(cards_by_order[order.id])
        payments = payments_by_order.get(order.id, [])
        paid_quantity = sum(int(p["quantity"]) for p in payments)
        paid_total = sum(int(p["actual_total"]) for p in payments)
        locked_total = sum(int(p["locked_total"]) for p in payments)
        reference_price: int | None = None
        reference_date: str | None = None
        if order.category is OrderCategory.FLIGHT and route and dates:
            date_set = set(dates)
            for snap in snapshots_by_route.get(route, []):
                if snap.checked_at >= start and snap.date in date_set:
                    reference_price = int(snap.min_price)
                    reference_date = snap.date
                    break
        saved_amount: int | None = None
        if reference_price is not None and paid_quantity > 0 and paid_total > 0:
            saved_amount = reference_price * paid_quantity - paid_total

        totals["cards_total"] += cards.get("total", 0)
        totals["cards_confirmed"] += cards.get("confirmed", 0)
        totals["cards_rejected"] += cards.get("rejected", 0)
        totals["cards_expired"] += cards.get("expired", 0)
        totals["cards_pending"] += cards.get("pending", 0)
        totals["polls_total"] += polls_by_order.get(order.id, 0)
        totals["notified_total"] += notified_by_order.get(order.id, 0)
        totals["wait_hours_total"] += wait_hours
        if order.status in ACTIVE_STATUSES:
            totals["active_orders"] += 1
        elif order.status is OrderStatus.EXECUTED:
            totals["executed_orders"] += 1
        elif order.status is OrderStatus.CANCELLED:
            totals["cancelled_orders"] += 1
        elif order.status is OrderStatus.EXPIRED:
            totals["expired_orders"] += 1
        if payments:
            totals["paid_orders"] += 1
            totals["paid_total"] += paid_total
        if reference_price is not None:
            totals["reference_priced_orders"] += 1
        if saved_amount is not None:
            totals["saving_orders"] += 1
            totals["net_saved_total"] += saved_amount
            if saved_amount >= 0:
                totals["saved_total"] += saved_amount
            else:
                totals["overpaid_total"] += -saved_amount

        items.append(
            {
                "order_id": order.id,
                "target": order.target,
                "category": order.category.value,
                "status": order.status.value,
                "route": route,
                "dates": dates,
                "activated_at_local": _iso_local(start),
                "ended_at_local": _iso_local(end) if terminal else None,
                "wait_hours": wait_hours,
                "polls": polls_by_order.get(order.id, 0),
                "notified": notified_by_order.get(order.id, 0),
                "cards": cards,
                "payment_count": len(payments),
                "paid_quantity": paid_quantity,
                "paid_total": paid_total,
                "locked_total": locked_total if payments else None,
                "reference_price": reference_price,
                "reference_date": reference_date,
                "saved_amount": saved_amount,
                "budget_max": order.budget_max,
            }
        )

    decided = totals["cards_confirmed"] + totals["cards_rejected"] + totals["cards_expired"]
    totals["confirm_rate"] = (
        round(totals["cards_confirmed"] / decided, 4) if decided > 0 else 0.0
    )
    totals["wait_hours_total"] = round(totals["wait_hours_total"], 2)
    return {
        "generated_at_local": utc_to_local(current).strftime("%Y-%m-%d %H:%M"),
        "price_basis": price_basis,
        "summary": totals,
        "orders": items[:limit],
        "disclaimer": DISCLAIMER,
    }


__all__ = ["build_wait_recap", "DISCLAIMER"]
