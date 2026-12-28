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


_OUTCOME_LABELS = {
    "candidate": "命中候选",
    "hit": "命中",
    "no_quotes": "暂无报价",
    "source_failed": "数据源暂时失败",
    "filtered": "被偏好条件过滤",
    "over_budget": "超出预算",
    "no_budget": "无预算内报价",
    "same_as_last": "与上次相同（避免重复打扰）",
}
_OUTCOME_ADVICE = {
    "over_budget": "可打开等待体检查看放宽预算/日期的历史命中，再决定是否改单",
    "filtered": "偏好条件过滤了部分报价，可在等待体检里模拟放宽时段/直飞/航司",
    "no_quotes": "暂无可比报价，继续蹲守积累样本；不要编造命中率",
    "source_failed": "数据源暂时异常，系统会自动重试/熔断恢复",
    "same_as_last": "候选报价与上次相同，AI 选择不重复打扰",
    "no_budget": "暂无预算内报价，可等待体检查看预算放宽阶梯",
}

WEEKLY_DISCLAIMER = (
    "每周等待复盘为本地记录汇总：巡检/决策卡/付款来自本人数据，命中次数为历史统计而非未来保证；"
    "偏好观察只基于你明确的改单行为，拒绝决策卡不会被直接当作错误标签；AI 不代付、不自动下单"
)


def build_weekly_review(
    session_factory: sessionmaker,
    user_id: str,
    *,
    now: datetime | None = None,
    price_basis: str = "final",
    observations: list[dict] | None = None,
) -> dict:
    """每周等待复盘（只读汇总，零云端调用）：近 7 天活动 + 全量成绩单 + 行为观察。"""
    from app.models import AIAutoAction, AIStrategyProposal, AIWatchLog

    current = now or now_utc()
    start = current - timedelta(days=7)
    base = build_wait_recap(
        session_factory, user_id, now=current, price_basis=price_basis, limit=50
    )
    with session_factory() as session:
        order_ids = list(
            session.scalars(
                select(DelegationOrder.id).where(DelegationOrder.user_id == user_id)
            ).all()
        )
        outcomes: dict[str, int] = defaultdict(int)
        polls = 0
        cards = {"total": 0, "confirmed": 0, "rejected": 0, "expired": 0, "pending": 0}
        if order_ids:
            diag_rows = session.execute(
                select(OrderPollDiagnostic.outcome, func.count())
                .where(
                    OrderPollDiagnostic.order_id.in_(order_ids),
                    OrderPollDiagnostic.created_at >= start,
                )
                .group_by(OrderPollDiagnostic.outcome)
            ).all()
            for outcome, count in diag_rows:
                key = str(outcome or "unknown")
                outcomes[key] = outcomes.get(key, 0) + int(count or 0)
                polls += int(count or 0)
            card_rows = session.execute(
                select(DecisionCard.status, func.count())
                .where(
                    DecisionCard.order_id.in_(order_ids),
                    DecisionCard.created_at >= start,
                )
                .group_by(DecisionCard.status)
            ).all()
            for status, count in card_rows:
                key = status.value if isinstance(status, CardStatus) else str(status)
                cards["total"] += int(count or 0)
                cards[key] = cards.get(key, 0) + int(count or 0)
            pay_rows = list(
                session.scalars(
                    select(Receipt).where(
                        Receipt.order_id.in_(order_ids),
                        Receipt.action == ReceiptAction.PAYMENT_CONFIRMED,
                        Receipt.created_at >= start,
                    )
                ).all()
            )
        else:
            pay_rows = []
        payments_count = 0
        paid_total = 0
        for receipt in pay_rows:
            detail = dict(receipt.detail or {})
            amount = _to_int(detail.get("paid_amount"))
            if amount is None:
                amount = _to_int(detail.get("total_price")) or 0
            payments_count += 1
            paid_total += max(0, int(amount))
        watch_rows = session.execute(
            select(AIWatchLog.action, func.count())
            .where(AIWatchLog.user_id == user_id, AIWatchLog.created_at >= start)
            .group_by(AIWatchLog.action)
        ).all()
        watch_by_action = {str(action): int(count or 0) for action, count in watch_rows}
        proposal_rows = session.execute(
            select(AIStrategyProposal.status, func.count())
            .where(
                AIStrategyProposal.user_id == user_id,
                AIStrategyProposal.created_at >= start,
            )
            .group_by(AIStrategyProposal.status)
        ).all()
        proposal_by_status = {str(status): int(count or 0) for status, count in proposal_rows}
        action_rows = session.execute(
            select(AIAutoAction.status, func.count())
            .where(AIAutoAction.user_id == user_id, AIAutoAction.created_at >= start)
            .group_by(AIAutoAction.status)
        ).all()
        auto_by_status = {str(status): int(count or 0) for status, count in action_rows}
    decided = cards["confirmed"] + cards["rejected"] + cards["expired"]
    confirm_rate = round(cards["confirmed"] / decided, 4) if decided > 0 else 0.0
    blocker_priority = {
        "over_budget": 0,
        "filtered": 1,
        "no_budget": 2,
        "no_quotes": 3,
        "source_failed": 4,
        "same_as_last": 5,
    }
    blocker_keys = sorted(
        (key for key in outcomes if key not in ("candidate", "hit")),
        key=lambda key: (-outcomes[key], blocker_priority.get(key, 9), key),
    )
    top_blockers = [
        {
            "outcome": key,
            "label": _OUTCOME_LABELS.get(key, key),
            "count": outcomes[key],
            "advice": _OUTCOME_ADVICE.get(key, "继续蹲守并积累更多巡检样本"),
        }
        for key in blocker_keys[:3]
    ]
    observations = list(observations or [])
    pending_obs = [item for item in observations if isinstance(item, dict) and item.get("status") == "pending"]
    watch_rounds = sum(watch_by_action.values())
    insights: list[str] = []
    if polls == 0:
        insights.append("本周暂无新的巡检记录：确认委托已激活并开启真实盯票，或等待下一次巡检。")
    if top_blockers:
        top = top_blockers[0]
        insights.append(f"本周主要卡在「{top['label']}」（{top['count']} 次）：{top['advice']}。")
    elif polls > 0:
        insights.append(f"本周完成 {polls} 轮巡检，暂未出现明显卡点。")
    if cards["total"] > 0:
        insights.append(
            f"本周生成 {cards['total']} 张决策卡：确认 {cards['confirmed']} 张、拒绝 {cards['rejected']} 张、"
            f"过期 {cards['expired']} 张，确认率 {round(confirm_rate * 100, 1)}%。"
        )
    else:
        insights.append("本周没有生成决策卡，AI 值守会在命中条件时第一时间提醒你。")
    if payments_count > 0:
        insights.append(f"本周回填付款 {payments_count} 笔，实付合计 ¥{paid_total}。")
    if watch_rounds > 0:
        insights.append(
            f"AI 值守完成 {watch_rounds} 轮：静默观察 {watch_by_action.get('silent', 0)} 轮、"
            f"主动提醒 {watch_by_action.get('notify', 0)} 轮、策略建议 {watch_by_action.get('strategy_proposal', 0)} 轮。"
        )
    else:
        insights.append("本周暂无 AI 值守回合记录。")
    if pending_obs:
        insights.append(f"AI 从你的明确改单行为中观察到 {len(pending_obs)} 条偏好线索，可在下方采纳或忽略。")
    return {
        "format": "wingwatch-weekly-review-v1",
        "period": {
            "start_local": utc_to_local(start).strftime("%Y-%m-%d"),
            "end_local": utc_to_local(current).strftime("%Y-%m-%d"),
            "days": 7,
        },
        "generated_at_local": utc_to_local(current).strftime("%Y-%m-%d %H:%M"),
        "activity": {
            "polls": polls,
            "by_outcome": outcomes,
            "cards": cards,
            "confirm_rate": confirm_rate,
            "payments_count": payments_count,
            "paid_total": paid_total,
        },
        "top_blockers": top_blockers,
        "all_time": base.get("summary") or {},
        "ai_watch": {
            "rounds": watch_rounds,
            "by_action": watch_by_action,
        },
        "strategy_proposals": {
            "pending": proposal_by_status.get("pending", 0),
            "accepted": proposal_by_status.get("accepted", 0),
            "rejected": proposal_by_status.get("rejected", 0),
            "superseded": proposal_by_status.get("superseded", 0),
        },
        "auto_actions": {
            "done": auto_by_status.get("done", 0),
            "undone": auto_by_status.get("undone", 0),
        },
        "preference_observations": observations[:8],
        "insights": insights[:6],
        "disclaimer": WEEKLY_DISCLAIMER,
    }


__all__ = ["build_wait_recap", "build_weekly_review", "DISCLAIMER", "WEEKLY_DISCLAIMER"]
