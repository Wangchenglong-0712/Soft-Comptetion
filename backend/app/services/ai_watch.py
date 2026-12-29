"""事件驱动的 AI 值守回合：把 AI 放进盯守主循环，而不是只在用户打开时回答。

每个回合基于结构化事实（委托、最近巡检诊断、待确认卡、价格预测、等待体检 What-if、
价格快照变化、策略建议）与**事实信号**（price_drop / near_budget / deadline_soon /
source_degraded / strategy_candidate）决定：
- ``silent``：暂不打扰（继续观察），写日志说明理由；
- ``card_advice``：已命中并生成决策卡，准备购买建议并记录；
- ``strategy_proposal``：生成一条待用户确认的策略调整建议（绝不自动改单）；
- ``notify``：有值得主动提醒的事实信号（受冷却时间与信号白名单约束）；
- ``clarify``：需要向用户澄清的问题。

AI 主导软性决策：云端可用时优先由云端 AI 自主选择动作并可覆盖本地参考意见；
硬性命中（pending_cards>0）永远强制 card_advice、不得漏报，策略建议必须由真实历史证据
生成，改单/确认/付款/发消息仍由用户本人完成。云端不可用/仅本地 AI/护栏拒绝时自动
回退本地确定性判断；所有回合写入 ``ai_watch_logs`` 与 AI 审计（purpose='watch_round'）。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import CardStatus, OrderCategory, OrderStatus
from app.models import (
    AIAutoAction,
    AIInvocation,
    AIStrategyProposal,
    AIWatchLog,
    DecisionCard,
    DelegationOrder,
    FlightPriceSnapshot,
    OrderPollDiagnostic,
)
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import now_utc, utc_to_local
from app.services.fact_grounding import unexpected_numbers
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "AI 值守回合只基于本委托的结构化事实做判断与建议；硬性命中提醒仍由规则即时触发，"
    "所有改单/确认/付款必须由你本人确认，AI 不代付、不自动下单"
)

_HIT_OUTCOMES = {"candidate", "hit"}
_ALLOWED_ACTIONS = ("silent", "card_advice", "strategy_proposal", "notify", "clarify")
_ACTION_LABELS = {
    "silent": "静默观察",
    "card_advice": "已命中·购买建议",
    "strategy_proposal": "策略建议",
    "notify": "主动提醒",
    "clarify": "需要澄清",
}
_ACTIVE_STATUSES = (
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.AWAITING_PAYMENT,
)


class AIWatchError(ValueError):
    """值守回合无法执行（已关闭/委托不适用等）。"""


def watch_log_out(row: AIWatchLog) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "order_id": row.order_id,
        "trigger": row.trigger,
        "action": row.action,
        "action_label": _ACTION_LABELS.get(row.action, row.action),
        "summary": row.summary,
        "reason": row.reason,
        "detail": row.detail or {},
        "invocation_id": row.invocation_id,
        "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
        if row.created_at
        else None,
    }


class AIWatchService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        notifier=None,
        ws_notifier=None,
        forecast=None,
        wait_insight=None,
        strategy=None,
        advisor=None,
        auto_actions=None,
        llm: DeepSeekClient | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._notifier = notifier
        self._ws = ws_notifier
        self._forecast = forecast
        self._wait_insight = wait_insight
        self._strategy = strategy
        self._advisor = advisor
        self._auto_actions = auto_actions
        self._llm = llm
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or now_utc

    def set_auto_actions(self, auto_actions) -> None:
        self._auto_actions = auto_actions

    def set_advisor(self, advisor) -> None:
        self._advisor = advisor

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_watch_enabled", True))

    @property
    def llm_available(self) -> bool:
        return self._llm is not None

    def _record(self, **kwargs) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(**kwargs)

    def _cloud_quota_left(self, user_id: str | None) -> bool:
        if self._audit is None or not user_id:
            return True
        limit = int(getattr(self._settings, "ai_daily_cloud_call_limit", 0) or 0)
        token_limit = int(getattr(self._settings, "ai_daily_cloud_token_limit", 0) or 0)
        if limit <= 0 and token_limit <= 0:
            return True
        try:
            if limit > 0 and self._audit.count_cloud_today(user_id) >= limit:
                return False
            if token_limit > 0 and self._audit.count_cloud_tokens_today(user_id) >= token_limit:
                return False
            return True
        except Exception:  # noqa: BLE001
            return True

    def _recent_notify_exists(self, order_id: int, now) -> bool:
        cooldown = int(getattr(self._settings, "ai_watch_notify_cooldown_minutes", 360) or 0)
        if cooldown <= 0:
            return False
        cutoff = now - timedelta(minutes=cooldown)
        with self._session_factory() as session:
            row = session.scalars(
                select(AIWatchLog.id)
                .where(
                    AIWatchLog.order_id == order_id,
                    AIWatchLog.action == "notify",
                    AIWatchLog.created_at >= cutoff,
                )
                .limit(1)
            ).first()
        return row is not None

    # ---- 事实收集 ----

    def _gather_facts(self, order_id: int, trigger: str) -> dict | None:
        now = self._now_fn()
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                return None
            cond = dict(order.conditions or {})
            hours_to_expiry = None
            if order.valid_until is not None:
                hours_to_expiry = max(
                    0, int((order.valid_until - now).total_seconds() // 3600)
                )
            facts: dict[str, Any] = {
                "order_id": order.id,
                "user_id": order.user_id,
                "target": order.target,
                "category": order.category.value,
                "status": order.status.value,
                "current_status": order.status.value,
                "route": cond.get("route") or order.target,
                "date": cond.get("date")
                or (
                    f"{cond.get('date_start')}~{cond.get('date_end')}"
                    if cond.get("date_start") and cond.get("date_end")
                    else None
                ),
                "budget_max": order.budget_max,
                "quantity": order.quantity,
                "direct_only": cond.get("direct_only"),
                "time_pref": cond.get("time_pref"),
                "ai_autonomy": str(getattr(order, "ai_autonomy", None) or "assist"),
                "valid_until_local": utc_to_local(order.valid_until).strftime("%Y-%m-%d %H:%M")
                if order.valid_until
                else None,
                "hours_to_expiry": hours_to_expiry,
                "trigger": trigger,
                "now_local": utc_to_local(now).strftime("%Y-%m-%d %H:%M"),
            }
            diagnostics = list(
                session.scalars(
                    select(OrderPollDiagnostic)
                    .where(OrderPollDiagnostic.order_id == order_id)
                    .order_by(OrderPollDiagnostic.id.desc())
                    .limit(10)
                ).all()
            )
            outcomes = [row.outcome for row in diagnostics]
            consecutive_no_hit = 0
            for outcome in outcomes:
                if outcome in _HIT_OUTCOMES:
                    break
                consecutive_no_hit += 1
            latest = diagnostics[0] if diagnostics else None
            facts["diagnostics"] = {
                "rounds": len(diagnostics),
                "outcomes": outcomes,
                "last_outcome": outcomes[0] if outcomes else None,
                "last_total_quotes": getattr(latest, "total_quotes", None),
                "last_eligible": getattr(latest, "eligible", None),
                "last_in_budget": getattr(latest, "in_budget", None),
                "consecutive_no_hit": consecutive_no_hit,
            }
            pending_cards = list(
                session.scalars(
                    select(DecisionCard)
                    .where(
                        DecisionCard.order_id == order_id,
                        DecisionCard.status == CardStatus.PENDING,
                    )
                    .order_by(DecisionCard.id.desc())
                ).all()
            )
            facts["pending_cards"] = len(pending_cards)
            facts["latest_card"] = (
                {
                    "id": pending_cards[0].id,
                    "title": pending_cards[0].title,
                    "price": pending_cards[0].price,
                    "quantity": pending_cards[0].quantity,
                    "deadline_local": utc_to_local(pending_cards[0].deadline_at).strftime(
                        "%m-%d %H:%M"
                    ),
                }
                if pending_cards
                else None
            )
            pending_proposals = int(
                session.scalar(
                    select(func.count())
                    .select_from(AIStrategyProposal)
                    .where(
                        AIStrategyProposal.order_id == order_id,
                        AIStrategyProposal.status == "pending",
                    )
                )
                or 0
            )
            facts["pending_strategy_proposals"] = pending_proposals
            route = str(cond.get("route") or "")
            snapshots: list[FlightPriceSnapshot] = []
            if route:
                snapshots = list(
                    session.scalars(
                        select(FlightPriceSnapshot)
                        .where(
                            FlightPriceSnapshot.route == route,
                            FlightPriceSnapshot.price_basis
                            == (
                                "final"
                                if getattr(self._settings, "flight_fare_include_fees", True)
                                else "ticket"
                            ),
                        )
                        .order_by(
                            FlightPriceSnapshot.checked_at.desc(),
                            FlightPriceSnapshot.id.desc(),
                        )
                        .limit(2)
                    ).all()
                )
            if snapshots:
                latest_price = int(snapshots[0].min_price)
                previous_price = int(snapshots[1].min_price) if len(snapshots) > 1 else None
                change_pct = None
                if previous_price is not None and previous_price > 0:
                    change_pct = round(
                        (latest_price - previous_price) / previous_price * 100.0, 2
                    )
                facts["price"] = {
                    "latest_min_price": latest_price,
                    "previous_min_price": previous_price,
                    "change_pct": change_pct,
                }
            else:
                facts["price"] = None
            facts["forecast"] = None
            facts["wait_insight"] = None
            facts["recommendations"] = []
            report = None
            if self._wait_insight is not None and order.category is OrderCategory.FLIGHT:
                try:
                    report = self._wait_insight.build_report(
                        order_id, trigger="watch_round", persist=False
                    )
                except Exception:  # noqa: BLE001
                    report = None
            if report:
                current = report.get("current") or {}
                history = report.get("history") or {}
                attribution = report.get("attribution") or {}
                recs = [
                    item
                    for item in (report.get("recommendations") or [])
                    if isinstance(item, dict)
                ]
                facts["wait_insight"] = {
                    "candidate_count": int(history.get("candidate_count") or 0),
                    "current_hits": int(current.get("hits") or 0),
                    "attribution_primary": (attribution.get("primary") or [])[:3],
                    "top_recommendation": (
                        {
                            "id": recs[0].get("id"),
                            "title": recs[0].get("title"),
                            "description": recs[0].get("description"),
                            "hits": recs[0].get("hits"),
                            "delta_hits": recs[0].get("delta_hits"),
                        }
                        if recs
                        else None
                    ),
                }
                facts["recommendations"] = recs
        if self._forecast is not None and facts["category"] == OrderCategory.FLIGHT.value:
            try:
                fc = self._forecast.build_forecast(order_id)
                if fc.get("sufficient_data"):
                    facts["forecast"] = {
                        "current_price": fc.get("current_price"),
                        "history_low": fc.get("history_low"),
                        "history_high": fc.get("history_high"),
                        "buy_score": fc.get("buy_score"),
                        "recommendation": fc.get("recommendation"),
                        "recommendation_label": fc.get("recommendation_label"),
                        "confidence": fc.get("confidence"),
                    }
                else:
                    facts["forecast"] = {
                        "sufficient_data": False,
                        "sample_count": fc.get("sample_count") or 0,
                    }
            except Exception:  # noqa: BLE001
                facts["forecast"] = None
        # 可提醒/可建议的结构化信号：云端 AI 只能在这些有事实依据的信号内决定「打扰或建议」，
        # 避免编造理由，同时把软性判断权真正交给 AI（不再由本地规则预先否决）。
        signals: dict[str, Any] = {}
        threshold = abs(
            float(getattr(self._settings, "ai_watch_price_drop_notify_pct", 5.0) or 5.0)
        )
        price = facts.get("price") or {}
        change_pct = price.get("change_pct")
        if change_pct is not None and float(change_pct) <= -threshold:
            signals["price_drop"] = {
                "change_pct": change_pct,
                "latest_min_price": price.get("latest_min_price"),
                "previous_min_price": price.get("previous_min_price"),
            }
        budget = facts.get("budget_max")
        latest_price = price.get("latest_min_price")
        if (
            budget is not None
            and latest_price is not None
            and int(latest_price) > int(budget)
            and int(latest_price) - int(budget) <= max(1, round(int(budget) * 0.1))
        ):
            signals["near_budget"] = {
                "latest_min_price": int(latest_price),
                "budget_max": int(budget),
                "over_budget": int(latest_price) - int(budget),
            }
        hours_left = facts.get("hours_to_expiry")
        if hours_left is not None and int(hours_left) <= 24:
            signals["deadline_soon"] = {"hours_to_expiry": int(hours_left)}
        wait_insight = facts.get("wait_insight") or {}
        recommendations = facts.get("recommendations") or []
        if (
            int(wait_insight.get("candidate_count") or 0) > 0
            and recommendations
            and not facts.get("pending_strategy_proposals")
        ):
            top = recommendations[0] if isinstance(recommendations[0], dict) else {}
            signals["strategy_candidate"] = {
                "candidate_count": int(wait_insight.get("candidate_count") or 0),
                "top_title": top.get("title"),
                "delta_hits": top.get("delta_hits"),
            }
        outcomes = (facts.get("diagnostics") or {}).get("outcomes") or []
        if len(outcomes) >= 2 and outcomes[0] == outcomes[1] == "source_failed":
            signals["source_degraded"] = {"consecutive_failures": 2}
        facts["signals"] = signals
        return facts

    # ---- 本地确定性判断 ----

    def _local_decision(self, facts: dict, trigger: str) -> dict:
        if facts["status"] not in {s.value for s in _ACTIVE_STATUSES}:
            return {
                "action": "silent",
                "summary": "委托已结束，无需继续值守",
                "reason": f"当前状态：{facts['status']}",
                "notify_title": None,
                "notify_body": None,
            }
        if facts.get("pending_cards"):
            card = facts.get("latest_card") or {}
            return {
                "action": "card_advice",
                "summary": (
                    f"已命中预算并生成决策卡（¥{card.get('price')} × {card.get('quantity')}），"
                    "AI 购买建议已准备好，等待你本人确认或拒绝"
                ),
                "reason": "命中属于硬性事件，规则已即时推送决策卡；AI 补充购买建议与风险提示，不代替你确认或付款",
                "notify_title": None,
                "notify_body": None,
            }
        wi = facts.get("wait_insight") or {}
        recs = facts.get("recommendations") or []
        diag = facts.get("diagnostics") or {}
        if (
            recs
            and int(wi.get("candidate_count") or 0) > 0
            and not facts.get("pending_strategy_proposals")
            and int(diag.get("consecutive_no_hit") or 0) >= 1
            and int(diag.get("rounds") or 0) >= 1
        ):
            top = recs[0]
            return {
                "action": "strategy_proposal",
                "summary": (
                    f"连续 {diag.get('consecutive_no_hit')} 轮未命中，已生成策略调整建议："
                    f"{top.get('title')}（历史预计可命中 {top.get('hits')} 次，+{top.get('delta_hits')}）"
                ),
                "reason": "基于等待体检的历史 What-if 估算，给出可选的放宽条件；需你确认后才会改单",
                "notify_title": None,
                "notify_body": None,
            }
        price = facts.get("price") or {}
        change_pct = price.get("change_pct")
        threshold = abs(float(getattr(self._settings, "ai_watch_price_drop_notify_pct", 5.0) or 5.0))
        if change_pct is not None and float(change_pct) <= -threshold:
            return {
                "action": "notify",
                "summary": (
                    f"同航线最低价较上次下降 {abs(float(change_pct)):.1f}%"
                    f"（¥{price.get('previous_min_price')} → ¥{price.get('latest_min_price')}）"
                ),
                "reason": "价格变化幅度达到 AI 主动提醒阈值，但尚未命中当前条件；由你决定是否调整预算或继续等",
                "notify_title": f"价格变化：{facts['route']} 降至 ¥{price.get('latest_min_price')}",
                "notify_body": (
                    f"{facts['route']} 最低价从 ¥{price.get('previous_min_price')} 变为 "
                    f"¥{price.get('latest_min_price')}（约 {change_pct}%），尚未命中你的当前条件；"
                    "可打开望航查看走势或等待体检。"
                ),
            }
        last_outcome = diag.get("last_outcome")
        reason_map = {
            "no_quotes": "本轮暂无报价，继续观察",
            "source_failed": "数据源暂时不可用，继续等待下次巡检",
            "filtered": "报价被偏好条件过滤，未达到提醒条件",
            "over_budget": "有符合偏好的报价但超出预算，继续蹲守",
            "same_as_last": "候选报价与上次相同，避免重复打扰",
            "no_budget": "暂无预算内报价，继续蹲守",
            None: "暂无新的价格变化或待确认事项",
        }
        outcome_reason = reason_map.get(last_outcome, "条件未变化，继续蹲守")
        if wi.get("candidate_count", 0) > 0 and recs:
            outcome_reason += "；如需调整可查看等待体检或策略建议"
        return {
            "action": "silent",
            "summary": f"暂不打扰：{outcome_reason}",
            "reason": outcome_reason,
            "notify_title": None,
            "notify_body": None,
        }

    # ---- 云端判断（AI 主导软性决策 + 事实信号约束 + 数字护栏） ----

    _NOTIFY_SIGNAL_KEYS = ("price_drop", "near_budget", "deadline_soon", "source_degraded")

    def _cloud_decide(
        self, user_id: str, facts: dict, local: dict
    ) -> tuple[dict, dict]:
        started = time.monotonic()
        signals = facts.get("signals") or {}
        facts_payload = {
            "order": {
                "order_id": facts["order_id"],
                "target": facts["target"],
                "route": facts["route"],
                "date": facts["date"],
                "budget_max": facts["budget_max"],
                "quantity": facts["quantity"],
                "status": facts["status"],
                "valid_until_local": facts["valid_until_local"],
                "hours_to_expiry": facts.get("hours_to_expiry"),
                "ai_autonomy": facts.get("ai_autonomy"),
            },
            "diagnostics": facts.get("diagnostics"),
            "pending_cards": facts.get("pending_cards"),
            "pending_strategy_proposals": facts.get("pending_strategy_proposals"),
            "price": facts.get("price"),
            "wait_insight": facts.get("wait_insight"),
            "forecast": facts.get("forecast"),
            "signals": signals,
            "local_reference": {
                "action": local.get("action"),
                "summary": local.get("summary"),
                "reason": local.get("reason"),
            },
        }
        facts_text = json.dumps(facts_payload, ensure_ascii=False)
        system_prompt = (
            "你是「望航 WingWatch」的 AI 值守主理人。你有权在给定事实 JSON 的范围内自主决定"
            "这一轮是静默观察、主动提醒、生成待确认策略建议，还是向用户澄清问题。"
            "local_reference 只是本地规则的参考意见，不是硬性指令：只要事实与 signals 支持，"
            "你可以覆盖它（例如把低价值提醒降为 silent，或在 local 沉默时基于 signal 主动提醒）。\n"
            "可选动作：\n"
            "- silent：暂不打扰，继续观察；\n"
            "- notify：仅在 signals 中存在 price_drop / near_budget / deadline_soon / source_degraded "
            "之一时使用，并在 signal 字段写对应 key；\n"
            "- card_advice：仅当 pending_cards>0 时使用（已命中，必须提醒）；\n"
            "- strategy_proposal：仅在 signals 中存在 strategy_candidate 时使用（生成待用户确认的放宽建议）；\n"
            "- clarify：事实/条件不足或需要用户确认时提出一个具体问题。\n"
            "硬性约束：若 pending_cards>0 必须选 card_advice；不得编造价格、日期、航班号、余票或命中次数；"
            "不得声称已改单/已下单/已付款/已确认决策卡/已发送消息。\n"
            "只输出 JSON 对象：{\"action\": \"silent|notify|card_advice|strategy_proposal|clarify\", "
            "\"signal\": \"仅 notify 时填 signals 中的 key，否则为空\", "
            "\"summary\": \"一句给用户看的中文结论\", \"reason\": \"一句判断依据\", "
            "\"notify_title\": \"仅 action=notify 时的标题，可为空\", "
            "\"notify_body\": \"仅 action=notify 时的正文，可为空\"}。\n"
            "所有数字必须原样来自事实 JSON，否则不要写数字；保持简洁、克制、可信。"
        )
        data, usage = chat_json_with_usage(self._llm, system_prompt, facts_text)
        if not isinstance(data, dict):
            err = LLMError("LLM 输出格式错误（不是 JSON 对象），已拒绝")
            err.usage = usage  # type: ignore[attr-defined]
            raise err
        unexpected = unexpected_numbers(data, facts_text)
        if unexpected:
            err = LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
            err.unexpected_numbers = unexpected  # type: ignore[attr-defined]
            err.usage = usage  # type: ignore[attr-defined]
            raise err
        action = str(data.get("action") or "").strip()
        signal = str(data.get("signal") or "").strip()
        local_action = str(local.get("action") or "silent")
        pending_cards = int(facts.get("pending_cards") or 0)
        if pending_cards > 0:
            # 硬性命中永远不能被 AI 静默：规则护栏强制 card_advice
            action = "card_advice"
        elif action not in ("silent", "notify", "card_advice", "strategy_proposal", "clarify"):
            action = "silent"
        if action == "card_advice" and pending_cards <= 0:
            raise LLMError("AI 选择 card_advice 但当前没有待确认决策卡，已拒绝")
        if action == "strategy_proposal" and "strategy_candidate" not in signals:
            raise LLMError("AI 选择 strategy_proposal 但当前没有可用的历史策略信号，已拒绝")
        if action == "notify":
            if signal not in self._NOTIFY_SIGNAL_KEYS or signal not in signals:
                raise LLMError("AI 选择 notify 但缺少有效的事实信号（signal），已拒绝")
        else:
            signal = "strategy_candidate" if action == "strategy_proposal" else ""
        summary = str(data.get("summary") or "").strip()[:360] or local.get("summary", "")
        reason = str(data.get("reason") or "").strip()[:360] or local.get("reason", "")
        if action == "notify":
            notify_title = str(data.get("notify_title") or "").strip()[:120] or local.get(
                "notify_title"
            )
            notify_body = str(data.get("notify_body") or "").strip()[:400] or local.get(
                "notify_body"
            )
            if not notify_title:
                notify_title = f"AI 值守提醒：{facts.get('route')}"
            if not notify_body:
                notify_body = summary
        else:
            notify_title = None
            notify_body = None
        decision = {
            "action": action,
            "summary": summary,
            "reason": reason,
            "notify_title": notify_title,
            "notify_body": notify_body,
            "signal": signal or None,
            "local_action": local_action,
            "source": "cloud_llm",
            "provider": "deepseek",
            "model": getattr(self._llm, "model", self._settings.deepseek_model),
            "mode": "cloud",
            "fallback_reason": None,
            "latency_ms": int((time.monotonic() - started) * 1000),
            "usage": usage,
        }
        return decision, {"usage": usage, "latency_ms": decision["latency_ms"]}

    # ---- 单个委托的一轮值守 ----

    def evaluate_order(
        self,
        order_id: int,
        *,
        trigger: str = "poll",
        allow_cloud: bool = True,
    ) -> dict | None:
        if not self.enabled:
            return None
        facts = self._gather_facts(order_id, trigger)
        if facts is None:
            return None
        now = self._now_fn()
        user_id = str(facts["user_id"])
        local = self._local_decision(facts, trigger)
        cloud_allowed = cloud_allowed_for(self._ai_policy, user_id) if self._ai_policy else True
        cloud_eligible = (
            bool(allow_cloud)
            and self._llm is not None
            and cloud_allowed
            and self._cloud_quota_left(user_id)
        )
        started = time.monotonic()
        guardrail_reason: str | None = None
        guardrail_unexpected = None
        if cloud_eligible:
            # AI 主导软性决策：云端在事实信号范围内自主选择动作并可覆盖本地参考意见；
            # 失败或护栏拒绝时才回退本地确定性判断。
            try:
                decision, _meta = self._cloud_decide(user_id, facts, local)
            except LLMError as exc:
                guardrail_reason = str(exc)[:200]
                guardrail_unexpected = getattr(exc, "unexpected_numbers", None)
                logger.warning("值守回合云端判断失败，使用本地判断: %s", exc)
                decision = {
                    **local,
                    "signal": None,
                    "local_action": local.get("action"),
                    "source": "local_model",
                    "provider": "local",
                    "model": "local-watch-v1",
                    "mode": "fallback",
                    "fallback_reason": guardrail_reason,
                    "latency_ms": int((time.monotonic() - started) * 1000),
                    "usage": getattr(exc, "usage", None),
                }
        else:
            fallback_reason = None
            if self._llm is None:
                fallback_reason = "未配置云端模型，使用本地值守规则"
            elif not cloud_allowed:
                fallback_reason = "用户已开启仅本地 AI，跳过云端判断"
            elif allow_cloud and not self._cloud_quota_left(user_id):
                fallback_reason = "今日云端 AI 调用已达上限，使用本地值守规则"
            decision = {
                **local,
                "signal": None,
                "local_action": local.get("action"),
                "source": "local_model",
                "provider": "local",
                "model": "local-watch-v1",
                "mode": "local",
                "fallback_reason": fallback_reason,
                "latency_ms": int((time.monotonic() - started) * 1000),
                "usage": None,
            }
        # 策略建议必须由真实历史证据生成：AI 或本地给出 strategy_proposal 后统一经策略师校验
        strategy_created: dict | None = None
        if decision["action"] == "strategy_proposal":
            if self._strategy is not None:
                strategy_trigger = (
                    f"ai_watch_cloud:{trigger}"
                    if decision.get("mode") == "cloud"
                    else f"watch_round:{trigger}"
                )
                try:
                    strategy_created = self._strategy.generate_adjustment(
                        order_id, trigger=strategy_trigger, user_id=user_id
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("值守回合生成策略建议失败（忽略）: order=%s", order_id)
                    strategy_created = None
            if strategy_created is None:
                decision.update(
                    {
                        "action": "silent",
                        "summary": "暂不打扰：AI 判断可给出策略建议，但历史证据不足，不编造调整建议",
                        "reason": "策略师未找到有历史证据的放宽项，继续积累样本",
                        "notify_title": None,
                        "notify_body": None,
                    }
                )
                decision["constraint"] = "strategy_evidence_missing"
        # 通知冷却：AI/本地决定 notify 若仍在冷却期则降为 silent
        if decision["action"] == "notify" and self._recent_notify_exists(order_id, now):
            decision.update(
                {
                    "action": "silent",
                    "summary": "暂不打扰：近期已有 AI 主动提醒，等待冷却结束",
                    "reason": "同一委托的主动提醒仍在冷却期内",
                    "notify_title": None,
                    "notify_body": None,
                }
            )
            decision["constraint"] = "notify_cooldown"
        # 统一写一条 AI 审计（云端/本地/降级 + 护栏结果 + 决策差异）
        mode = str(decision.get("mode") or "local")
        if mode == "cloud":
            audit_provider = str(decision.get("provider") or "deepseek")
            audit_model = str(decision.get("model") or self._settings.deepseek_model)
            audit_mode, audit_status, checks_passed = "cloud", "ok", True
        elif mode == "fallback":
            audit_provider, audit_model = "local", "local-watch-v1"
            audit_mode, audit_status = "fallback", "fallback"
            checks_passed = (
                "事实之外的数字" not in (guardrail_reason or "")
                and "已拒绝" not in (guardrail_reason or "")
            )
        else:
            audit_provider, audit_model = "local", "local-watch-v1"
            audit_mode, audit_status, checks_passed = "local", "ok", True
        audit_detail = {
            "trigger": trigger,
            "action": decision["action"],
            "local_action": decision.get("local_action") or local.get("action"),
            "signal": decision.get("signal"),
            "constraint": decision.get("constraint"),
            "last_outcome": facts["diagnostics"].get("last_outcome"),
            "consecutive_no_hit": facts["diagnostics"].get("consecutive_no_hit"),
            "strategy_proposal_id": (strategy_created or {}).get("id"),
            "candidate_count": (facts.get("wait_insight") or {}).get("candidate_count"),
            "price_change_pct": (facts.get("price") or {}).get("change_pct"),
            "fallback_reason": guardrail_reason or decision.get("fallback_reason"),
        }
        if guardrail_unexpected:
            audit_detail["unexpected_numbers"] = [str(item) for item in guardrail_unexpected[:10]]
        invocation_id = self._record(
            purpose="watch_round",
            provider=audit_provider,
            model=audit_model,
            mode=audit_mode,
            status=audit_status,
            latency_ms=int(decision.get("latency_ms") or 0),
            user_id=user_id,
            order_id=order_id,
            input_summary=f"值守回合 #{order_id} {facts['route']} · {trigger}",
            output_summary=f"{_ACTION_LABELS.get(decision['action'], decision['action'])}：{decision['summary']}",
            checks_passed=checks_passed,
            detail=audit_detail,
            usage=decision.get("usage"),
        )
        compact_detail = {
            "trigger": trigger,
            "action": decision["action"],
            "local_action": decision.get("local_action") or local.get("action"),
            "signal": decision.get("signal"),
            "constraint": decision.get("constraint"),
            "last_outcome": facts["diagnostics"].get("last_outcome"),
            "consecutive_no_hit": facts["diagnostics"].get("consecutive_no_hit"),
            "rounds": facts["diagnostics"].get("rounds"),
            "pending_cards": facts.get("pending_cards"),
            "strategy_proposal_id": (strategy_created or {}).get("id"),
            "strategy_title": (strategy_created or {}).get("title"),
            "option_id": (strategy_created or {}).get("option_id"),
            "candidate_count": (facts.get("wait_insight") or {}).get("candidate_count"),
            "current_hits": (facts.get("wait_insight") or {}).get("current_hits"),
            "price_change_pct": (facts.get("price") or {}).get("change_pct"),
            "latest_min_price": (facts.get("price") or {}).get("latest_min_price"),
            "forecast_recommendation": (facts.get("forecast") or {}).get("recommendation"),
            "notify_title": decision.get("notify_title"),
            "notify_body": decision.get("notify_body"),
            "source": decision.get("source"),
            "mode": decision.get("mode"),
            "fallback_reason": decision.get("fallback_reason") or guardrail_reason,
            "ai_decided": decision.get("mode") == "cloud",
        }
        with self._session_factory.begin() as session:
            row = AIWatchLog(
                user_id=user_id,
                order_id=order_id,
                trigger=trigger[:32],
                action=decision["action"],
                summary=str(decision.get("summary") or "")[:400],
                reason=str(decision.get("reason") or "")[:400],
                detail=compact_detail,
                invocation_id=invocation_id,
                created_at=now,
            )
            session.add(row)
            session.flush()
            log_out = watch_log_out(row)
        # 首次巡检/值守回合（非命中时刻）：助手代办档位下生成可撤销的 AI 值守计划摘要
        if trigger != "hit" and self._auto_actions is not None:
            try:
                self._auto_actions.on_order_activated(order_id)
            except Exception:  # noqa: BLE001
                logger.exception("首次值守的 AI 计划摘要生成失败（忽略）: order=%s", order_id)
        # 实时推送到用户端/管理端界面（不额外制造系统通知）
        if self._ws is not None:
            try:
                push_log = getattr(self._ws, "push_watch_log", None)
                if callable(push_log):
                    push_log(log_out)
                if strategy_created and callable(getattr(self._ws, "push_strategy_proposal", None)):
                    self._ws.push_strategy_proposal(strategy_created)
            except Exception:  # noqa: BLE001
                logger.exception("推送值守日志失败（忽略）: order=%s", order_id)
        # 主动提醒：走通知扇出（WS/外通道按各自能力；无方法自动跳过）
        if decision["action"] == "notify":
            payload = {
                "title": decision.get("notify_title") or f"AI 值守提醒：{facts['route']}",
                "body": decision.get("notify_body") or decision.get("summary"),
                "order_id": order_id,
                "action": "notify",
                "log_id": log_out["id"],
            }
            if self._notifier is not None:
                try:
                    fn = getattr(self._notifier, "notify_ai_watch", None)
                    if callable(fn):
                        fn(user_id, payload)
                except Exception:  # noqa: BLE001
                    logger.exception("推送 AI 值守提醒失败（忽略）: order=%s", order_id)
            # 助手代办授权下：把本次 AI 主动提醒整理成一条可撤销的价格洞察备忘
            if self._auto_actions is not None:
                try:
                    self._auto_actions.on_watch_notify(
                        order_id, facts=facts, decision=decision, log_id=log_out["id"]
                    )
                except Exception:  # noqa: BLE001
                    logger.exception("AI 主动提醒备忘生成失败（忽略）: order=%s", order_id)
        if strategy_created is not None and self._auto_actions is not None:
            try:
                self._auto_actions.on_strategy_proposal(order_id, strategy_created)
            except Exception:  # noqa: BLE001
                logger.exception("AI 策略建议小代办生成失败（忽略）: order=%s", order_id)
        result = {
            **log_out,
            "strategy_proposal": strategy_created,
            "mode": decision.get("mode"),
            "source": decision.get("source"),
            "fallback_reason": decision.get("fallback_reason") or guardrail_reason,
            "signal": decision.get("signal"),
            "local_action": decision.get("local_action") or local.get("action"),
        }
        return result

    # ---- 钩子：激活 / 巡检后 / 命中决策卡 / 付款确认 / 定时清扫 ----

    def on_order_activated(self, order_id: int) -> dict | None:
        """委托生效后的 AI 接管：助手代办档位下立即生成可撤销的 AI 值守计划摘要。"""
        if self._auto_actions is None:
            return None
        try:
            return self._auto_actions.on_order_activated(order_id)
        except Exception:  # noqa: BLE001
            logger.exception("激活后的 AI 值守计划生成失败（忽略）: order=%s", order_id)
            return None

    def on_poll(self, order_ids: list[int] | None = None, *, trigger: str = "poll") -> dict:
        stats = {
            "evaluated": 0,
            "silent": 0,
            "notify": 0,
            "strategy_proposal": 0,
            "card_advice": 0,
            "clarify": 0,
            "errors": 0,
        }
        if not self.enabled:
            return stats
        ids = list(order_ids or [])
        max_orders = int(getattr(self._settings, "ai_watch_max_orders_per_tick", 50) or 50)
        for order_id in ids[:max_orders]:
            try:
                log = self.evaluate_order(int(order_id), trigger=trigger)
            except Exception:  # noqa: BLE001
                logger.exception("AI 值守回合异常（忽略）: order=%s", order_id)
                stats["errors"] += 1
                continue
            if log is None:
                continue
            stats["evaluated"] += 1
            action = log.get("action")
            if action in stats:
                stats[action] += 1
        return stats

    def on_card_hit(self, order_id: int, card_id: int | None = None) -> dict | None:
        """决策卡生成后的 AI 值守回合：生成购买建议/行动建议并可在授权档位触发可逆小代办。"""
        if not self.enabled:
            return None
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None or order.category is not OrderCategory.FLIGHT:
                return None
        try:
            log = self.evaluate_order(order_id, trigger="hit")
        except Exception:  # noqa: BLE001
            logger.exception("决策卡命中后的 AI 值守回合失败（忽略）: order=%s", order_id)
            log = None
        if self._auto_actions is not None:
            try:
                self._auto_actions.on_card_hit(order_id, card_id)
            except Exception:  # noqa: BLE001
                logger.exception("决策卡命中后的 AI 可逆小代办失败（忽略）: order=%s", order_id)
        return log

    def on_payment_confirmed(self, order_id: int) -> None:
        if self._auto_actions is not None:
            try:
                self._auto_actions.on_payment_confirmed(order_id)
            except Exception:  # noqa: BLE001
                logger.exception("付款确认后的 AI 可逆小代办失败（忽略）: order=%s", order_id)

    def tick(self) -> dict:
        """定期清扫时评估到期值守的蹲守委托（按冷却间隔限频，避免刷屏与成本失控）。"""
        stats = {
            "evaluated": 0,
            "silent": 0,
            "notify": 0,
            "strategy_proposal": 0,
            "card_advice": 0,
            "clarify": 0,
            "errors": 0,
        }
        if not self.enabled:
            return stats
        interval_minutes = int(
            getattr(self._settings, "ai_watch_min_interval_minutes", 360) or 360
        )
        now = self._now_fn()
        cutoff = now - timedelta(minutes=max(1, interval_minutes))
        max_orders = int(getattr(self._settings, "ai_watch_max_orders_per_tick", 50) or 50)
        with self._session_factory() as session:
            orders = list(
                session.scalars(
                    select(DelegationOrder)
                    .where(
                        DelegationOrder.status.in_(
                            [OrderStatus.WATCHING, OrderStatus.TRIGGERED]
                        )
                    )
                    .order_by(DelegationOrder.id.desc())
                    .limit(max_orders)
                ).all()
            )
            last_by_order: dict[int, Any] = {}
            order_ids = [order.id for order in orders]
            if order_ids:
                rows = session.execute(
                    select(AIWatchLog.order_id, func.max(AIWatchLog.created_at))
                    .where(AIWatchLog.order_id.in_(order_ids))
                    .group_by(AIWatchLog.order_id)
                ).all()
                last_by_order = {int(oid): ts for oid, ts in rows if oid is not None}
            due_ids = [
                order.id
                for order in orders
                if last_by_order.get(order.id) is None or last_by_order[order.id] <= cutoff
            ]
        for order_id in due_ids[:max_orders]:
            try:
                log = self.evaluate_order(order_id, trigger="sweep")
            except Exception:  # noqa: BLE001
                logger.exception("定时 AI 值守回合异常（忽略）: order=%s", order_id)
                stats["errors"] += 1
                continue
            if log is None:
                continue
            stats["evaluated"] += 1
            action = log.get("action")
            if action in stats:
                stats[action] += 1
        return stats

    # ---- 查询/管理端指标 ----

    def list_logs(
        self,
        user_id: str | None = None,
        *,
        order_id: int | None = None,
        action: str | None = None,
        limit: int = 30,
    ) -> dict:
        limit = max(1, min(int(limit), 200))
        with self._session_factory() as session:
            stmt = select(AIWatchLog).order_by(AIWatchLog.id.desc()).limit(limit)
            if user_id:
                stmt = stmt.where(AIWatchLog.user_id == user_id)
            if order_id is not None:
                stmt = stmt.where(AIWatchLog.order_id == order_id)
            if action:
                stmt = stmt.where(AIWatchLog.action == action)
            rows = list(session.scalars(stmt).all())
        return {"logs": [watch_log_out(row) for row in rows]}

    def ops_stats(self) -> dict:
        with self._session_factory() as session:
            logs = list(session.scalars(select(AIWatchLog)).all())
            proposals = list(session.scalars(select(AIStrategyProposal)).all())
            actions = list(session.scalars(select(AIAutoAction)).all())
        by_action: dict[str, int] = {}
        by_trigger: dict[str, int] = {}
        by_mode: dict[str, int] = {}
        for row in logs:
            by_action[row.action] = by_action.get(row.action, 0) + 1
            by_trigger[row.trigger] = by_trigger.get(row.trigger, 0) + 1
            detail = row.detail or {}
            mode = str(detail.get("mode") or "local")
            by_mode[mode] = by_mode.get(mode, 0) + 1
        proposal_by_status: dict[str, int] = {}
        for row in proposals:
            proposal_by_status[row.status] = proposal_by_status.get(row.status, 0) + 1
        accepted = proposal_by_status.get("accepted", 0)
        resolved = accepted + proposal_by_status.get("rejected", 0)
        action_by_type: dict[str, int] = {}
        for row in actions:
            action_by_type[row.action_type] = action_by_type.get(row.action_type, 0) + 1
        cloud_rounds = int(by_mode.get("cloud", 0))
        fallback_rounds = int(by_mode.get("fallback", 0))
        local_rounds = int(by_mode.get("local", 0))
        total_rounds = len(logs)
        return {
            "total_rounds": total_rounds,
            "silent_rounds": by_action.get("silent", 0),
            "notify_rounds": by_action.get("notify", 0),
            "card_advice_rounds": by_action.get("card_advice", 0),
            "strategy_rounds": by_action.get("strategy_proposal", 0),
            "clarify_rounds": by_action.get("clarify", 0),
            "cloud_rounds": cloud_rounds,
            "local_rounds": local_rounds,
            "fallback_rounds": fallback_rounds,
            "ai_decision_share": round(cloud_rounds / total_rounds, 4)
            if total_rounds > 0
            else 0.0,
            "by_action": by_action,
            "by_trigger": by_trigger,
            "by_mode": by_mode,
            "strategy_proposals": {
                "total": len(proposals),
                "pending": proposal_by_status.get("pending", 0),
                "accepted": accepted,
                "rejected": proposal_by_status.get("rejected", 0),
                "superseded": proposal_by_status.get("superseded", 0),
                "acceptance_rate": round(accepted / resolved, 4) if resolved > 0 else 0.0,
            },
            "auto_actions": {
                "total": len(actions),
                "done": sum(1 for row in actions if row.status == "done"),
                "undone": sum(1 for row in actions if row.status == "undone"),
                "by_type": action_by_type,
            },
        }

    def dominance_stats(self) -> dict:
        """AI 主导率（内部工程口径）：把「AI 触达、AI 决策、AI 代办、AI 建议采纳」量化。

        说明：这是面向内部迭代的透明分解指标，不是外部基准或真实用户效果证明；
        公式固定写入返回体，所有数值都来自库内真实记录，无数据时如实返回 0。
        """
        with self._session_factory() as session:
            orders = list(session.scalars(select(DelegationOrder)).all())
            logs = list(session.scalars(select(AIWatchLog)).all())
            proposals = list(session.scalars(select(AIStrategyProposal)).all())
            actions = list(session.scalars(select(AIAutoAction)).all())
            invocations = list(session.scalars(select(AIInvocation)).all())
        order_ids = {order.id for order in orders}
        orders_total = len(order_ids)
        assist_orders = sum(
            1
            for order in orders
            if str(getattr(order, "ai_autonomy", "assist") or "assist") == "assist"
        )
        touched_orders = {
            row.order_id
            for row in logs
            if row.order_id is not None and row.order_id in order_ids
        }
        touched_orders |= {
            row.order_id
            for row in proposals
            if row.order_id is not None and row.order_id in order_ids
        }
        touched_orders |= {
            row.order_id
            for row in actions
            if row.order_id is not None and row.order_id in order_ids
        }
        touched_orders |= {
            row.order_id
            for row in invocations
            if row.order_id is not None and row.order_id in order_ids
        }
        auto_covered_orders = {
            row.order_id
            for row in actions
            if row.status == "done"
            and row.order_id is not None
            and row.order_id in order_ids
        }
        total_rounds = len(logs)
        cloud_rounds = 0
        cloud_action_rounds = 0
        for row in logs:
            detail = row.detail or {}
            if str(detail.get("mode") or "local") == "cloud":
                cloud_rounds += 1
                if row.action != "silent":
                    cloud_action_rounds += 1
        accepted = sum(1 for row in proposals if row.status == "accepted")
        rejected = sum(1 for row in proposals if row.status == "rejected")
        resolved = accepted + rejected
        watch_decision_share = round(cloud_rounds / total_rounds, 4) if total_rounds else 0.0
        assist_autonomy_share = round(assist_orders / orders_total, 4) if orders_total else 0.0
        ai_touch_share = round(len(touched_orders) / orders_total, 4) if orders_total else 0.0
        proposal_acceptance_rate = round(accepted / resolved, 4) if resolved else 0.0
        auto_action_coverage = (
            round(len(auto_covered_orders) / orders_total, 4) if orders_total else 0.0
        )
        weights = {
            "watch_decision_share": 0.35,
            "assist_autonomy_share": 0.2,
            "ai_touch_share": 0.15,
            "proposal_acceptance_rate": 0.15,
            "auto_action_coverage": 0.15,
        }
        components = {
            "watch_decision_share": watch_decision_share,
            "assist_autonomy_share": assist_autonomy_share,
            "ai_touch_share": ai_touch_share,
            "proposal_acceptance_rate": proposal_acceptance_rate,
            "auto_action_coverage": auto_action_coverage,
        }
        composite = round(
            sum(components[key] * weight for key, weight in weights.items()), 4
        )
        if composite >= 0.75:
            level = "high"
        elif composite >= 0.45:
            level = "medium"
        elif composite > 0:
            level = "emerging"
        else:
            level = "no_data"
        return {
            "format": "wingwatch-ai-dominance-v1",
            "composite_rate": composite,
            "composite_percent": round(composite * 100, 1),
            "level": level,
            "weights": weights,
            "components": components,
            "inputs": {
                "orders_total": orders_total,
                "assist_orders": assist_orders,
                "ai_touched_orders": len(touched_orders),
                "auto_action_covered_orders": len(auto_covered_orders),
                "watch_rounds_total": total_rounds,
                "watch_rounds_cloud": cloud_rounds,
                "watch_rounds_cloud_action": cloud_action_rounds,
                "strategy_proposals_accepted": accepted,
                "strategy_proposals_rejected": rejected,
                "auto_actions_total": len(actions),
                "auto_actions_done": sum(1 for row in actions if row.status == "done"),
            },
            "formula": "0.35*watch_decision_share + 0.20*assist_autonomy_share + 0.15*ai_touch_share + 0.15*proposal_acceptance_rate + 0.15*auto_action_coverage",
            "note": "内部工程口径（AI 主导率），基于库内真实记录；无数据时如实返回 0，不代表真实用户效果或外部基准",
        }

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "cloud_llm_available": self._llm is not None,
            "min_interval_minutes": int(
                getattr(self._settings, "ai_watch_min_interval_minutes", 360) or 360
            ),
            "notify_cooldown_minutes": int(
                getattr(self._settings, "ai_watch_notify_cooldown_minutes", 360) or 360
            ),
            "note": "事件驱动的 AI 值守回合：硬性命中由规则即时通知；软性判断（静默/提醒/策略建议/澄清）优先由 AI 基于事实信号自主决定，本地规则仅作降级兜底",
            "disclaimer": DISCLAIMER,
        }


__all__ = ["AIWatchService", "AIWatchError", "watch_log_out", "DISCLAIMER"]
