"""决策解释服务：把预测/等待洞察/决策卡/偏好事实组织成「买/等/确认」的可解释建议。

可信约束：
- 只使用结构化事实（订单、待确认决策卡、本地预测与校准、等待体检、长期偏好）；
- 云端 LLM 只负责叙述，输出数字必须来自事实，否则拒绝并回退本地模板；
- 用户开启「仅本地 AI」/未配置模型/云端失败时优雅降级到本地模板；
- 只读建议：不改单、不确认决策卡、不代付；写入 AI 审计（purpose='decision_explain'）。
"""

from __future__ import annotations

import json
import logging
import re
import time

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import DecisionCard, DelegationOrder
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import shanghai_now, utc_to_local
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage

logger = logging.getLogger(__name__)

DISCLAIMER = "AI 解释仅基于本地历史统计与订单事实，不构成价格保证；是否确认/付款由你本人决定，最终以飞猪官方页面为准"

_STANCE_LABELS = {
    "buy_now": "可考虑锁定",
    "watch": "继续观察",
    "wait": "可再等等",
    "insufficient_data": "样本不足，暂不判断",
}
_ALLOWED_STANCES = tuple(_STANCE_LABELS)


class DecisionExplainError(ValueError):
    """委托单不支持决策解释（如非机票）。"""


def _numbers(text: str) -> set[str]:
    return set(re.findall(r"\d+(?:\.\d+)?", str(text or "")))


def _strip_generic(text: str) -> str:
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", str(text or ""))
    cleaned = re.sub(
        r"\d+(?:\.\d+)?\s*(?:小时|分钟|天|ml|mL|ML|Wh|wh|cm|kg|公里|km)", " ", cleaned
    )
    return cleaned


def _grounded(output, allowed_text: str) -> bool:
    allowed = _numbers(allowed_text)
    output_text = _strip_generic(json.dumps(output, ensure_ascii=False))
    return _numbers(output_text).issubset(allowed)


class DecisionExplainService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        forecast,
        wait_insight=None,
        preferences=None,
        llm: DeepSeekClient | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._forecast = forecast
        self._wait_insight = wait_insight
        self._preferences = preferences
        self._llm = llm
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or shanghai_now

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_explain_enabled", True))

    def _record(self, **kwargs) -> int | None:
        if self._audit is None:
            return None
        return self._audit.record(**kwargs)

    def _cloud_quota_left(self, user_id: str) -> bool:
        if self._audit is None:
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

    def _load_card(self, session, order_id: int, card_id: int | None) -> DecisionCard | None:
        stmt = select(DecisionCard).where(DecisionCard.order_id == order_id)
        if card_id is not None:
            stmt = stmt.where(DecisionCard.id == card_id)
        return session.scalars(stmt.order_by(DecisionCard.id.desc()).limit(1)).first()

    def _preference_notes(self, user_id: str) -> tuple[list[str], dict]:
        if self._preferences is None:
            return [], {}
        try:
            profile = self._preferences.get_profile(user_id, refresh=False)
        except Exception:  # noqa: BLE001
            return [], {}
        entries = profile.get("entries") or {}
        notes: list[str] = []
        summary: dict = {}
        for key, entry in list(entries.items())[:8]:
            if not isinstance(entry, dict):
                continue
            value = entry.get("value")
            if value in (None, ""):
                continue
            summary[key] = value
            label = str(entry.get("label") or key)
            notes.append(f"你记录的长期偏好：{label}（仅作参考，不改变当前委托条件）")
        return notes[:3], summary

    def _local_explain(self, order: DelegationOrder, card: DecisionCard | None, forecast: dict,
                       insight: dict | None, pref_notes: list[str]) -> dict:
        cond = dict(order.conditions or {})
        route = cond.get("route") or order.target
        budget = order.budget_max
        sufficient = bool(forecast.get("sufficient_data"))
        rec = forecast.get("recommendation") if sufficient else "insufficient_data"
        stance = rec if rec in _ALLOWED_STANCES else "watch"
        reasons: list[str] = []
        risks: list[str] = []
        if card is not None:
            deadline = utc_to_local(card.deadline_at).strftime("%m-%d %H:%M")
            reasons.append(
                f"已命中你的条件：决策卡 #{card.id}「{card.title}」¥{card.price} × {card.quantity}，"
                f"确认截止 {deadline}"
            )
            risks.append("决策卡有倒计时，超时会自动释放回蹲守；是否购买由你本人点击确认")
        if sufficient:
            current = forecast.get("current_price")
            low = forecast.get("history_low")
            high = forecast.get("history_high")
            if current is not None and low is not None and high is not None:
                reasons.append(f"当前估算价 ¥{current}，历史区间 ¥{low}–¥{high}")
            trend = forecast.get("trend") or {}
            if trend.get("change_pct") is not None:
                direction_label = {"up": "上行", "down": "下行", "flat": "平稳"}.get(
                    str(trend.get("direction")), "平稳"
                )
                reasons.append(f"近期趋势{direction_label}（约 {trend.get('change_pct')}%/天）")
            pct = forecast.get("probability_percent")
            if pct is not None:
                reasons.append(
                    f"校准后的买入时机概率约 {pct}%（{forecast.get('probability_label')}），"
                    f"时机评分 {forecast.get('buy_score')}/100"
                )
            if forecast.get("confidence") in ("medium", "low"):
                risks.append(
                    f"当前样本置信度为 {forecast.get('confidence')}（{forecast.get('sample_count')} 条报价），"
                    "结论可能随新报价变化"
                )
        else:
            reasons.append(
                f"历史报价样本不足（已采集 {forecast.get('sample_count') or 0} 条），暂不给出买/等判断"
            )
            risks.append("样本不足时模型不会过度自信，建议继续蹲守积累报价")
        if insight:
            summary = insight.get("summary")
            if summary:
                reasons.append(f"等待体检：{summary}")
            recommendations = insight.get("recommendations") or []
            if isinstance(recommendations, list) and recommendations:
                top = recommendations[0]
                if isinstance(top, dict) and top.get("title"):
                    reasons.append(f"值得考虑的放宽：{top.get('title')}（需你本人确认后才会改单）")
        reasons.extend(pref_notes)
        if budget is not None:
            reasons.append(f"目标预算上限 ¥{budget}，{order.quantity} 张，航线/日期：{route}")
            if card is not None and card.price is not None and card.price > budget:
                risks.append("决策卡价格高于预算上限，请核对含税明细后再决定")
        risks.append("价格预测基于历史报价统计，不构成价格保证")
        risks.append("含税估算/核价来源最终以飞猪官方结算页为准；AI 不代付、不自动下单")
        if stance == "buy_now":
            headline = "当前更偏向可考虑锁定：价格位置与趋势评分较高"
        elif stance == "wait":
            headline = "当前更建议再等等：价格位置/趋势评分偏低"
        elif stance == "watch":
            headline = "当前建议继续观察：评分中性，保持预算提醒"
        else:
            headline = "历史样本不足：暂不判断买卖时机，继续积累报价"
        if card is not None:
            headline = "已命中预算，下面是买/等依据与风险，请核对后由你本人决定"
        return {
            "stance": stance,
            "stance_label": _STANCE_LABELS.get(stance, stance),
            "headline": headline,
            "reasons": reasons[:6],
            "risks": risks[:5],
            "preference_notes": pref_notes,
        }

    def _enhance_cloud(self, user_id: str, order_id: int, order: DelegationOrder, facts: dict,
                       local: dict, purpose: str = "decision_explain") -> dict:
        started = time.monotonic()
        facts_text = json.dumps(facts, ensure_ascii=False)
        system_prompt = (
            "你是「望航 WingWatch」的决策解释助手。只能使用给定事实 JSON 中的信息，"
            "不得编造价格、日期、航班号或订单号；不得声称已下单/已付款/已改单。\n"
            "只输出 JSON 对象：{\"stance\": \"buy_now|watch|wait|insufficient_data\", "
            "\"headline\": \"一句话结论\", \"reasons\": [\"依据1\", \"依据2\"], "
            "\"risks\": [\"风险/注意事项1\", \"风险/注意事项2\"], \"preference_notes\": [\"偏好参考\"]}。\n"
            "注意：输出中出现的所有数字（金额/日期/数量/评分/概率）必须原样来自事实 JSON，"
            "否则不要写；语气克制，强调最终由用户本人确认，不代付、不自动下单。"
        )
        data, usage = chat_json_with_usage(self._llm, system_prompt, facts_text)
        if not isinstance(data, dict) or not _grounded(data, facts_text):
            error = LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
            error.usage = usage  # type: ignore[attr-defined]
            raise error
        stance = str(data.get("stance") or "").strip()
        if stance not in _ALLOWED_STANCES:
            stance = local["stance"]
        reasons = [str(x).strip()[:220] for x in (data.get("reasons") or []) if str(x).strip()][:6]
        risks = [str(x).strip()[:220] for x in (data.get("risks") or []) if str(x).strip()][:5]
        pref = [str(x).strip()[:220] for x in (data.get("preference_notes") or []) if str(x).strip()][:3]
        payload = {
            **local,
            "stance": stance,
            "stance_label": _STANCE_LABELS.get(stance, stance),
            "headline": str(data.get("headline") or "").strip()[:160] or local["headline"],
            "reasons": reasons or local["reasons"],
            "risks": risks or local["risks"],
            "preference_notes": pref or local["preference_notes"],
            "source": "cloud_llm",
            "provider": "deepseek",
            "model": getattr(self._llm, "model", self._settings.deepseek_model),
            "mode": "cloud",
            "fallback_reason": None,
        }
        latency_ms = int((time.monotonic() - started) * 1000)
        invocation_id = self._record(
            purpose=purpose,
            provider="deepseek",
            model=payload["model"],
            mode="cloud",
            status="ok",
            latency_ms=latency_ms,
            user_id=user_id,
            order_id=order_id,
            input_summary=f"订单 #{order_id} {facts.get('route') or order.target}",
            output_summary=f"{payload['stance_label']}：{payload['headline']}",
            checks_passed=True,
            detail={"stance": stance, "source": "cloud_llm"},
            usage=usage,
        )
        payload["invocation_id"] = invocation_id
        return payload

    def explain(
        self,
        order_id: int,
        *,
        card_id: int | None = None,
        user_id: str | None = None,
        purpose: str = "decision_explain",
    ) -> dict:
        started = time.monotonic()
        if not self.enabled:
            raise DecisionExplainError("决策解释能力已关闭")
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category.value != "flight":
                raise DecisionExplainError("仅机票委托支持 AI 决策解释")
            card = self._load_card(session, order_id, card_id)
            card_payload = None
            if card is not None:
                card_payload = {
                    "id": card.id,
                    "title": card.title,
                    "price": card.price,
                    "quantity": card.quantity,
                    "status": card.status.value,
                    "deadline_local": utc_to_local(card.deadline_at).strftime("%m-%d %H:%M"),
                    "fare_source": card.fare_source,
                    "reasons": card.reasons or [],
                }
                session.expunge(card)
            session.expunge(order)
        forecast = self._forecast.build_forecast(order_id)
        insight = None
        if self._wait_insight is not None:
            try:
                insight = self._wait_insight.build_report(order_id, trigger="manual", persist=False)
            except Exception:  # noqa: BLE001  # 等待洞察失败不影响解释
                logger.exception("决策解释读取等待体检失败（忽略）: order=%s", order_id)
        pref_notes, pref_summary = self._preference_notes(user_id or order.user_id)
        local = self._local_explain(order, card, forecast, insight, pref_notes)
        forecast_summary = {
            "sufficient_data": bool(forecast.get("sufficient_data")),
            "sample_count": forecast.get("sample_count"),
            "current_price": forecast.get("current_price"),
            "history_low": forecast.get("history_low"),
            "history_high": forecast.get("history_high"),
            "buy_score": forecast.get("buy_score"),
            "recommendation": forecast.get("recommendation"),
            "recommendation_label": forecast.get("recommendation_label"),
            "probability_buy": forecast.get("probability_buy"),
            "probability_percent": forecast.get("probability_percent"),
            "probability_label": forecast.get("probability_label"),
            "confidence": forecast.get("confidence"),
            "calibration": {
                "method": (forecast.get("calibration") or {}).get("method"),
                "direction_accuracy": (forecast.get("calibration") or {}).get("direction_accuracy"),
                "brier_score": (forecast.get("calibration") or {}).get("brier_score"),
            },
        }
        facts = {
            "order_id": order.id,
            "target": order.target,
            "route": (order.conditions or {}).get("route"),
            "date": (order.conditions or {}).get("date")
            or (order.conditions or {}).get("date_start"),
            "budget_max": order.budget_max,
            "quantity": order.quantity,
            "status": order.status.value,
            "pending_card": card_payload,
            "forecast": forecast_summary,
            "wait_insight_summary": (insight or {}).get("summary"),
            "top_recommendation": ((insight or {}).get("recommendations") or [None])[0],
            "preferences": pref_summary,
        }
        cloud_allowed = cloud_allowed_for(self._ai_policy, user_id or order.user_id)
        owner = user_id or order.user_id
        cloud_eligible = (
            self._llm is not None
            and cloud_allowed
            and self._cloud_quota_left(owner)
        )
        fallback_reason = None
        if cloud_eligible:
            try:
                payload = self._enhance_cloud(
                    owner, order_id, order, facts, local, purpose=purpose
                )
            except LLMError as exc:
                fallback_reason = str(exc)[:200]
                logger.warning("决策解释云端增强失败，使用本地模板: %s", exc)
                payload = {
                    **local,
                    "source": "local_model",
                    "provider": "local",
                    "model": "local-explain-v1",
                    "mode": "fallback",
                    "fallback_reason": fallback_reason,
                }
                invocation_id = self._record(
                    purpose=purpose,
                    provider="local",
                    model="local-explain-v1",
                    mode="fallback",
                    status="fallback",
                    latency_ms=int((time.monotonic() - started) * 1000),
                    user_id=owner,
                    order_id=order_id,
                    input_summary=f"订单 #{order_id} {facts.get('route') or order.target}",
                    output_summary=f"{payload['stance_label']}：{payload['headline']}",
                    checks_passed="事实之外的数字" not in fallback_reason,
                    detail={"fallback_reason": fallback_reason},
                    usage=getattr(exc, "usage", None),
                )
                payload["invocation_id"] = invocation_id
        else:
            if self._llm is None:
                fallback_reason = "未配置云端模型，使用本地解释模板"
            elif not cloud_allowed:
                fallback_reason = "用户已开启仅本地 AI，跳过云端调用"
            else:
                fallback_reason = "今日云端 AI 调用已达上限，使用本地解释模板"
            payload = {
                **local,
                "source": "local_model",
                "provider": "local",
                "model": "local-explain-v1",
                "mode": "local",
                "fallback_reason": fallback_reason,
            }
            invocation_id = self._record(
                purpose=purpose,
                provider="local",
                model="local-explain-v1",
                mode="local",
                status="ok",
                latency_ms=int((time.monotonic() - started) * 1000),
                user_id=owner,
                order_id=order_id,
                input_summary=f"订单 #{order_id} {facts.get('route') or order.target}",
                output_summary=f"{payload['stance_label']}：{payload['headline']}",
                checks_passed=True,
                detail={"fallback_reason": fallback_reason},
            )
            payload["invocation_id"] = invocation_id
        payload.update(
            {
                "order_id": order_id,
                "card": card_payload,
                "generated_at_local": self._now_fn().strftime("%Y-%m-%d %H:%M"),
                "forecast": forecast_summary,
                "disclaimer": DISCLAIMER,
            }
        )
        return payload

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "cloud_llm_available": self._llm is not None,
            "model": "local-explain-v1 / cloud narrative with numeric grounding",
        }


__all__ = ["DecisionExplainService", "DecisionExplainError", "DISCLAIMER"]
