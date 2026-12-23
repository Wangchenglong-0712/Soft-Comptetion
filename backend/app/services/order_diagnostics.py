"""未命中诊断报告：把每轮巡检的筛选漏斗转换成用户能看懂的原因说明。"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.models import OrderPollDiagnostic
from app.services.clock import utc_to_local

OUTCOME_LABELS = {
    "candidate": "出现符合预算的报价（已进入提醒流程）",
    "filtered": "有报价，但全部不符合偏好条件",
    "over_budget": "有符合偏好的报价，但均超出预算",
    "same_as_last": "报价与上次已通知相同，暂不重复打扰",
    "no_quotes": "数据源返回空结果（可能暂无航班或上游限流）",
    "source_failed": "数据源本轮不可用，未获得报价",
}

REJECT_REASON_LABELS = {
    "sold_out_or_invalid": "无航班号/无座",
    "departed": "已起飞",
    "not_direct": "非直飞",
    "flight_no_mismatch": "航班号不符",
    "cabin_mismatch": "舱等不符",
    "airline_mismatch": "航司不符",
    "duration_exceeded": "飞行时长超限",
    "arrive_too_late": "到达时间过晚",
    "baggage_insufficient": "免费行李额不足",
    "refundable_mismatch": "退票条件不符",
    "changeable_mismatch": "改签条件不符",
    "fare_tier_mismatch": "票价档位不符",
    "time_pref_mismatch": "起飞时段不符",
}


def _top_reasons(rejected: dict) -> list[tuple[str, int]]:
    items = [(str(k), int(v)) for k, v in (rejected or {}).items() if int(v or 0) > 0]
    items.sort(key=lambda item: (-item[1], item[0]))
    return items


def summarize_diagnostic(
    *,
    outcome: str,
    total_quotes: int,
    eligible: int,
    in_budget: int,
    rejected: dict,
) -> str:
    """生成一句话中文原因，避免只给英文代码。"""
    top = "、".join(
        f"{REJECT_REASON_LABELS.get(key, key)} {count} 个" for key, count in _top_reasons(rejected)[:3]
    )
    if outcome == "candidate":
        return f"本轮看到 {total_quotes} 个报价，其中 {eligible} 个符合偏好，已进入提醒/决策卡流程。"
    if outcome == "over_budget":
        return (
            f"本轮有 {eligible} 个报价符合偏好，但最低价仍超出当前预算；"
            "可等待降价或调整预算。"
        )
    if outcome == "same_as_last":
        return "符合条件的报价与上次已通知的价格/航班相同，为避免重复打扰暂不再次推送。"
    if outcome == "no_quotes":
        return "本轮数据源返回空结果，暂无可用报价（可能该日期暂无航班或上游限流）。"
    if outcome == "source_failed":
        return "本轮数据源不可用（失败或处于熔断冷却），未取得报价；系统会在下一轮继续尝试。"
    if outcome == "filtered" and top:
        return f"本轮看到 {total_quotes} 个报价，均未通过偏好筛选：{top}。"
    if outcome == "filtered":
        return f"本轮看到 {total_quotes} 个报价，均未通过偏好筛选。"
    return OUTCOME_LABELS.get(outcome, "暂无异常")


def build_order_diagnostics(
    session_factory: sessionmaker, order_id: int, *, limit: int = 20
) -> dict:
    window = max(1, min(int(limit or 20), 100))
    with session_factory() as session:
        rows = list(
            session.scalars(
                select(OrderPollDiagnostic)
                .where(OrderPollDiagnostic.order_id == order_id)
                .order_by(OrderPollDiagnostic.created_at.desc(), OrderPollDiagnostic.id.desc())
                .limit(window)
            ).all()
        )
    polls: list[dict] = []
    rejected_totals: dict[str, int] = {}
    outcomes: dict[str, int] = {}
    for row in rows:
        rejected = dict(row.rejected or {})
        for key, value in rejected.items():
            rejected_totals[str(key)] = rejected_totals.get(str(key), 0) + int(value or 0)
        outcomes[row.outcome] = outcomes.get(row.outcome, 0) + 1
        polls.append(
            {
                "id": row.id,
                "route": row.route,
                "query_dates": row.query_dates,
                "total_quotes": row.total_quotes,
                "eligible": row.eligible,
                "in_budget": row.in_budget,
                "outcome": row.outcome,
                "outcome_label": OUTCOME_LABELS.get(row.outcome, row.outcome),
                "rejected": rejected,
                "rejected_labels": [
                    {"reason": key, "label": REJECT_REASON_LABELS.get(key, key), "count": count}
                    for key, count in _top_reasons(rejected)
                ],
                "summary": summarize_diagnostic(
                    outcome=row.outcome,
                    total_quotes=row.total_quotes,
                    eligible=row.eligible,
                    in_budget=row.in_budget,
                    rejected=rejected,
                ),
                "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
                if row.created_at
                else None,
            }
        )
    latest = polls[0] if polls else None
    return {
        "order_id": order_id,
        "window": len(polls),
        "latest": latest,
        "summary": latest["summary"] if latest else "还没有巡检诊断记录；下一轮真实巡检后会生成。",
        "outcomes": outcomes,
        "rejected_totals": [
            {"reason": key, "label": REJECT_REASON_LABELS.get(key, key), "count": count}
            for key, count in _top_reasons(rejected_totals)
        ],
        "outcome_labels": OUTCOME_LABELS,
        "polls": polls,
    }


__all__ = [
    "OUTCOME_LABELS",
    "REJECT_REASON_LABELS",
    "build_order_diagnostics",
    "summarize_diagnostic",
]
