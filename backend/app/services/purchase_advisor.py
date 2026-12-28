"""AI 购买顾问：命中时刻把「时机判断 + 决策卡 + 历史备选 + 风险」组织成可执行的购买建议。

可信约束：
- 复用 DecisionExplainService（本地统计 + 事实约束叙述/数字护栏）与 TripAlternativesService 的历史备选；
- 只给建议，不确认决策卡、不代替用户付款/下单；所有结论最终以飞猪官方页面为准；
- 所有数字来自本地事实与已落库卡片，不编造；云端不可用/仅本地 AI 时使用本地模板；
- 审计 purpose='purchase_advice'（通过 DecisionExplainService 的 purpose 参数）。
"""

from __future__ import annotations

import logging
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import CardStatus, OrderCategory
from app.models import DecisionCard, DelegationOrder
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import now_utc, utc_to_local

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "AI 购买建议只基于本地历史统计、等待体检与已落库的决策卡/备选事实，不构成价格保证；"
    "是否确认与付款由你本人决定，AI 不代付、不自动下单，最终以飞猪官方页面为准"
)

_RECOMMENDATION_LABELS = {
    "buy_now": "可考虑锁定（由你本人确认）",
    "compare": "先对比备选再决定",
    "wait": "可再等等",
    "watch": "继续观察",
    "insufficient": "样本不足，暂不判断",
}


class PurchaseAdvisorService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        explain,
        alternatives=None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._explain = explain
        self._alternatives = alternatives
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_explain_enabled", True))

    def _load_card(self, session, order_id: int, card_id: int | None) -> DecisionCard | None:
        stmt = select(DecisionCard).where(DecisionCard.order_id == order_id)
        if card_id is not None:
            stmt = stmt.where(DecisionCard.id == card_id)
        else:
            # 优先取待确认卡片，其次取最近一张卡
            pending = session.scalars(
                stmt.where(DecisionCard.status == CardStatus.PENDING)
                .order_by(DecisionCard.id.desc())
                .limit(1)
            ).first()
            if pending is not None:
                return pending
        return session.scalars(stmt.order_by(DecisionCard.id.desc()).limit(1)).first()

    def _collect_alternatives(self, order_id: int, card: DecisionCard | None) -> list[dict]:
        if self._alternatives is None:
            return []
        try:
            payload = self._alternatives.build(order_id)
        except Exception:  # noqa: BLE001  # 没有历史报价时不展示备选
            return []
        candidates = payload.get("candidates") or []
        card_price = int(card.price) if card is not None and card.price is not None else None
        # 从决策卡标题/原因中无法可靠解析航班号时，仅按价格/日期/时段展示历史备选
        rows: list[dict] = []
        for item in candidates:
            if not isinstance(item, dict):
                continue
            price = item.get("price")
            try:
                price_int = int(price) if price is not None else None
            except (TypeError, ValueError):
                price_int = None
            rows.append(
                {
                    "date": item.get("date"),
                    "flight_no": item.get("flight_no"),
                    "airline": item.get("airline") or "",
                    "depart_time": item.get("depart_time") or "",
                    "duration_min": item.get("duration_min"),
                    "price": price_int,
                    "delta_vs_card": (price_int - card_price)
                    if price_int is not None and card_price is not None
                    else None,
                    "slot": item.get("slot"),
                    "slot_label": item.get("slot_label") or "",
                    "based_on": item.get("based_on") or "history_estimate",
                }
            )
            if len(rows) >= 3:
                break
        return rows

    def advice(
        self,
        order_id: int,
        *,
        card_id: int | None = None,
        user_id: str | None = None,
    ) -> dict:
        if not self.enabled:
            raise ValueError("AI 购买顾问能力已关闭")
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category is not OrderCategory.FLIGHT:
                raise ValueError("仅机票委托支持 AI 购买建议")
            owner = user_id or order.user_id
            card = self._load_card(session, order_id, card_id)
            card_payload = None
            if card is not None:
                remaining = max(0, int((card.deadline_at - now_utc()).total_seconds()))
                card_payload = {
                    "id": card.id,
                    "title": card.title,
                    "price": card.price,
                    "quantity": card.quantity,
                    "status": card.status.value,
                    "remaining_seconds": remaining,
                    "deadline_local": utc_to_local(card.deadline_at).strftime("%m-%d %H:%M"),
                    "weather": card.weather,
                    "fare_source": card.fare_source,
                }
                card_id = card.id
            budget = order.budget_max
            quantity = order.quantity
            session.expunge(order)
        explain = self._explain.explain(
            order_id, card_id=card_id, user_id=owner, purpose="purchase_advice"
        )
        stance = str(explain.get("stance") or "watch")
        card_pending = bool(
            card_payload
            and card_payload.get("status") == CardStatus.PENDING.value
            and (card_payload.get("remaining_seconds") or 0) > 0
        )
        if card_pending:
            recommendation = "compare" if stance == "wait" else "buy_now"
            if stance == "wait":
                summary = (
                    f"已命中预算（¥{card_payload['price']} × {card_payload['quantity']}），"
                    f"但时机评分偏低：先看看备选或再等；确认倒计时 {card_payload['deadline_local']} 截止，"
                    "是否确认由你本人决定。"
                )
            else:
                summary = (
                    f"已命中预算（¥{card_payload['price']} × {card_payload['quantity']}），"
                    f"时机判断：{explain.get('stance_label') or stance}；"
                    f"请在 {card_payload['deadline_local']} 前由你本人确认。"
                )
        else:
            recommendation = stance if stance in _RECOMMENDATION_LABELS else "watch"
            summary = str(explain.get("headline") or "")[:300]
        alternatives = self._collect_alternatives(order_id, card)
        if alternatives and recommendation == "buy_now":
            summary += f" 另附 {len(alternatives)} 个历史备选可对比（基于历史估算）。"
        price_vs_budget = None
        if budget is not None and card_payload is not None:
            price = int(card_payload.get("price") or 0)
            price_vs_budget = {
                "budget_max": budget,
                "card_price": price,
                "diff": price - int(budget),
                "within_budget": price <= int(budget),
            }
        risks = list(explain.get("risks") or [])
        if card_payload:
            risks.append("决策卡有倒计时，超时会自动释放回蹲守；是否购买由你本人点击确认")
        # 去重并限制条数
        deduped_risks: list[str] = []
        for item in risks:
            text = str(item)
            if text and text not in deduped_risks:
                deduped_risks.append(text)
        return {
            "format": "wingwatch-purchase-advice-v1",
            "order_id": order_id,
            "order_target": order.target,
            "card_id": card_id,
            "card": card_payload,
            "recommendation": recommendation,
            "recommendation_label": _RECOMMENDATION_LABELS.get(recommendation, recommendation),
            "stance": stance,
            "stance_label": explain.get("stance_label"),
            "headline": explain.get("headline") or _RECOMMENDATION_LABELS.get(recommendation),
            "summary": summary[:600],
            "reasons": list(explain.get("reasons") or [])[:6],
            "risks": deduped_risks[:6],
            "preference_notes": explain.get("preference_notes") or [],
            "alternatives": alternatives,
            "price_vs_budget": price_vs_budget,
            "budget_max": budget,
            "quantity": quantity,
            "forecast": explain.get("forecast"),
            "generated_at_local": self._now_fn().strftime("%Y-%m-%d %H:%M"),
            "source": explain.get("source"),
            "provider": explain.get("provider"),
            "model": explain.get("model"),
            "mode": explain.get("mode"),
            "fallback_reason": explain.get("fallback_reason"),
            "invocation_id": explain.get("invocation_id"),
            "disclaimer": DISCLAIMER,
        }

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": "decision explain facts + history alternatives + cloud/local template",
            "disclaimer": DISCLAIMER,
        }


__all__ = ["PurchaseAdvisorService", "DISCLAIMER"]
