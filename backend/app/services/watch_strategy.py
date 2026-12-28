"""AI 盯守策略师：把目标变成「主策略 + 放宽阶梯 + 备选对比」，并在等待中生成可确认的调整建议。

可信约束：
- 策略与放宽阶梯只基于 WaitInsightService 的历史 What-if 模拟与 TripAlternativesService 的历史备选，
  所有命中次数均为历史估算并带 ``is_estimate`` 标记，不构成未来保证；
- 生成的调整建议只是「待用户确认方案」，落库到 ``ai_strategy_proposals``，绝不自动改单；
- 用户采纳/拒绝后写入状态；采纳时回写 AI 审计 adopted=True；
- 不调用外部票务接口、不绕过验证码、不涉及代付。
"""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import OrderCategory, OrderStatus
from app.models import AIStrategyProposal, DelegationOrder
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import now_utc, utc_to_local
from app.services.fact_grounding import unexpected_numbers
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage
from app.services.order_service import OrderEditError, OrderService

logger = logging.getLogger(__name__)

DISCLAIMER = (
    "策略建议基于本地历史报价与等待体检的 What-if 模拟估算，不代表未来价格或命中保证；"
    "任何改单都必须经你本人确认后才会生效，AI 不代付、不自动下单"
)

_HIT_OUTCOMES = {"candidate", "hit"}
_MAX_PENDING_PER_ORDER = 3


class StrategyError(ValueError):
    """策略建议不适用于该委托或当前状态。"""


class StrategyPermissionError(PermissionError):
    """策略建议不属于当前用户。"""


def _date_text(cond: dict) -> str:
    if cond.get("date"):
        return str(cond["date"])
    if cond.get("date_start") and cond.get("date_end"):
        return f"{cond['date_start']}~{cond['date_end']}"
    return "未指定日期"


def proposal_out(row: AIStrategyProposal) -> dict:
    return {
        "id": row.id,
        "user_id": row.user_id,
        "order_id": row.order_id,
        "kind": row.kind,
        "status": row.status,
        "title": row.title,
        "summary": row.summary,
        "patch": row.patch or {},
        "evidence": row.evidence or {},
        "option_id": row.option_id,
        "source": row.source,
        "mode": row.mode,
        "invocation_id": row.invocation_id,
        "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M")
        if row.created_at
        else None,
        "resolved_at_local": utc_to_local(row.resolved_at).strftime("%m-%d %H:%M")
        if row.resolved_at
        else None,
    }


def _condition_summary(order: DelegationOrder) -> dict:
    cond = dict(order.conditions or {})
    labels: list[str] = []
    if cond.get("direct_only") == "true":
        labels.append("只看直飞")
    elif cond.get("direct_only") == "false":
        labels.append("接受中转")
    if cond.get("time_pref"):
        labels.append(f"时段偏好：{cond['time_pref']}")
    if cond.get("cabin"):
        labels.append(f"舱等：{cond['cabin']}")
    if cond.get("airline"):
        labels.append(f"航司：{cond['airline']}")
    if cond.get("refundable") == "true":
        labels.append("需可退")
    if cond.get("changeable") == "true":
        labels.append("需可改签")
    return {
        "route": cond.get("route") or order.target,
        "date": _date_text(cond),
        "budget_max": order.budget_max,
        "quantity": order.quantity,
        "preferences": labels,
        "valid_until_local": utc_to_local(order.valid_until).strftime("%Y-%m-%d %H:%M")
        if order.valid_until
        else None,
        "ai_autonomy": str(getattr(order, "ai_autonomy", None) or "advise"),
    }


def _option_out(option: dict, order: DelegationOrder) -> dict:
    latest = option.get("latest_hit") or {}
    return {
        "id": str(option.get("id") or ""),
        "dimension": option.get("dimension") or "",
        "title": str(option.get("title") or "")[:120],
        "description": str(option.get("description") or "")[:240],
        "patch": dict(option.get("patch") or {}),
        "apply_text": str(option.get("apply_text") or "")[:120],
        "is_combo": bool(option.get("is_combo")),
        "is_estimate": True,
        "estimated": True,
        "hits": int(option.get("hits") or option.get("hit_count") or 0),
        "delta_hits": int(option.get("delta_hits") or 0),
        "latest_hit": (
            {
                "price": latest.get("price"),
                "date": latest.get("date"),
                "flight_no": latest.get("flight_no"),
            }
            if isinstance(latest, dict) and latest
            else None
        ),
        "min_price": option.get("min_price"),
        "order_id": order.id,
    }


class WatchStrategyService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        wait_insight=None,
        alternatives=None,
        forecast=None,
        llm: DeepSeekClient | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        order_service: OrderService | None = None,
        ws_notifier=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._wait_insight = wait_insight
        self._alternatives = alternatives
        self._forecast = forecast
        self._llm = llm
        self._audit = audit
        self._ai_policy = ai_policy
        self._order_service = order_service
        self._ws = ws_notifier
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_watch_enabled", True))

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

    def _load_order(self, order_id: int) -> DelegationOrder:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            session.expunge(order)
        if order.category is not OrderCategory.FLIGHT:
            raise StrategyError("仅机票委托支持 AI 盯守策略与放宽建议")
        return order

    # ---- 主策略 / 放宽阶梯 / 备选 ----

    def build_plan(
        self,
        order_id: int,
        *,
        use_cloud: bool = False,
        user_id: str | None = None,
    ) -> dict:
        started = time.monotonic()
        order = self._load_order(order_id)
        owner = user_id or order.user_id
        summary = _condition_summary(order)
        report: dict | None = None
        report_error = None
        if self._wait_insight is not None:
            try:
                report = self._wait_insight.build_report(
                    order_id, trigger="strategy", persist=False
                )
            except Exception as exc:  # noqa: BLE001
                logger.info("策略师读取等待体检失败（降级为无历史估算）: %s", exc)
                report_error = str(exc)[:120]
        current = (report or {}).get("current") or {}
        history = (report or {}).get("history") or {}
        attribution = (report or {}).get("attribution") or {}
        recommendations = list((report or {}).get("recommendations") or [])
        ladder = [_option_out(item, order) for item in recommendations[:3]]
        attribution_primary = [
            {"label": item.get("label"), "count": item.get("count")}
            for item in (attribution.get("primary") or [])[:3]
        ]
        backups: list[dict] = []
        if self._alternatives is not None:
            try:
                alt = self._alternatives.build(order_id)
            except Exception:  # noqa: BLE001  # 没有历史报价时不展示备选
                alt = None
            if alt:
                for item in (alt.get("nearby_dates") or [])[:3]:
                    backups.append(
                        {
                            "type": "nearby_date",
                            "label": f"邻近日期 {item.get('date')}",
                            "date": item.get("date"),
                            "price": item.get("min_price"),
                            "delta_vs_base": item.get("delta_vs_base"),
                            "flight_no": item.get("flight_no"),
                            "depart_time": item.get("depart_time"),
                            "estimated": True,
                        }
                    )
                for slot_key, item in list((alt.get("by_time_slot") or {}).items())[:4]:
                    backups.append(
                        {
                            "type": "time_slot",
                            "label": item.get("label") or slot_key,
                            "date": item.get("date"),
                            "price": item.get("price"),
                            "delta_vs_base": None,
                            "flight_no": item.get("flight_no"),
                            "depart_time": item.get("depart_time"),
                            "estimated": True,
                        }
                    )
                backups = backups[:5]

        forecast_summary = None
        if self._forecast is not None:
            try:
                fc = self._forecast.build_forecast(order_id)
                if fc.get("sufficient_data"):
                    forecast_summary = {
                        "current_price": fc.get("current_price"),
                        "history_low": fc.get("history_low"),
                        "history_high": fc.get("history_high"),
                        "buy_score": fc.get("buy_score"),
                        "recommendation": fc.get("recommendation"),
                        "recommendation_label": fc.get("recommendation_label"),
                        "probability_percent": fc.get("probability_percent"),
                        "confidence": fc.get("confidence"),
                        "sample_count": fc.get("sample_count"),
                    }
                else:
                    forecast_summary = {
                        "sufficient_data": False,
                        "sample_count": fc.get("sample_count") or 0,
                    }
            except Exception:  # noqa: BLE001
                forecast_summary = None

        candidate_count = int(history.get("candidate_count") or 0)
        current_hits = int(current.get("hits") or 0)
        if candidate_count > 0:
            local_summary = (
                f"当前策略：{summary['route']} · {summary['date']} · 预算"
                f"{('¥' + str(summary['budget_max'])) if summary['budget_max'] is not None else '不限'}"
                f" · {summary['quantity']} 张。近 {history.get('days')} 天共 {candidate_count} 条历史候选，"
                f"按当前条件预计可命中 {current_hits} 次。"
            )
            if attribution_primary:
                local_summary += "主要卡在：" + "、".join(
                    f"{item['label']}（{item['count']} 次）" for item in attribution_primary
                ) + "。"
            if ladder:
                top = ladder[0]
                local_summary += (
                    f"最值得考虑的放宽是「{top['title']}」，历史预计多命中 {top['delta_hits']} 次。"
                )
            else:
                local_summary += "当前条件下暂无明显更优放宽，继续等待更多巡检样本。"
        else:
            local_summary = (
                f"当前策略：{summary['route']} · {summary['date']}。"
                "历史报价样本还不足，先按当前条件继续蹲守积累样本；"
                "下面暂不给出命中率估算，避免编造。"
            )
        local_headline = (
            f"已为 #{order_id} 生成盯守策略：{summary['route']}，"
            f"{summary['quantity']} 张"
        )
        option_notes: dict[str, str] = {}
        source = "local_model"
        provider = "local"
        model = "local-strategy-v1"
        mode = "local"
        fallback_reason = None
        invocation_id = None
        facts = {
            "order": {"order_id": order.id, **summary},
            "history": {
                "days": history.get("days"),
                "candidate_count": candidate_count,
                "routes": history.get("routes") or [],
            },
            "current": {
                "hits": current_hits,
                "hit_rate": current.get("hit_rate"),
                "min_price": current.get("min_price"),
                "budget_max": summary.get("budget_max"),
            },
            "attribution_primary": attribution_primary,
            "options": ladder,
            "backups": backups,
            "forecast": forecast_summary,
        }
        cloud_allowed = cloud_allowed_for(self._ai_policy, owner) if self._ai_policy else True
        cloud_eligible = (
            bool(use_cloud)
            and self._llm is not None
            and self.enabled
            and cloud_allowed
            and self._cloud_quota_left(owner)
        )
        if cloud_eligible:
            try:
                facts_text = json.dumps(facts, ensure_ascii=False)
                system_prompt = (
                    "你是「望航 WingWatch」的盯守策略师。只能使用给定事实 JSON 中的信息，"
                    "不得编造价格、日期、航班号、命中率或余票；不要声称已改单/已下单/已付款。\n"
                    "只输出 JSON 对象：{\"headline\": \"一句话策略标题\", \"summary\": \"2-3 句策略解读\", "
                    "\"option_notes\": [{\"id\": \"选项id\", \"note\": \"该放宽的一句说明\"}]}。\n"
                    "注意：出现的所有数字（金额/日期/次数/概率/评分）必须来自事实 JSON，否则不要写；"
                    "保持简洁口语化中文，强调放宽只是历史估算、需本人确认才会改单。"
                )
                data, usage = chat_json_with_usage(self._llm, system_prompt, facts_text)
                if not isinstance(data, dict):
                    raise LLMError("LLM 输出格式错误（不是 JSON 对象），已拒绝")
                unexpected = unexpected_numbers(data, facts_text)
                if unexpected:
                    err = LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
                    err.unexpected_numbers = unexpected  # type: ignore[attr-defined]
                    err.usage = usage  # type: ignore[attr-defined]
                    raise err
                local_headline = str(data.get("headline") or "").strip()[:160] or local_headline
                local_summary = str(data.get("summary") or "").strip()[:600] or local_summary
                raw_notes = data.get("option_notes")
                if isinstance(raw_notes, list):
                    for item in raw_notes:
                        if not isinstance(item, dict):
                            continue
                        oid = str(item.get("id") or "").strip()
                        note = str(item.get("note") or "").strip()[:200]
                        if oid and note:
                            option_notes[oid] = note
                source, provider, mode = "cloud_llm", "deepseek", "cloud"
                model = getattr(self._llm, "model", self._settings.deepseek_model)
                invocation_id = self._record(
                    purpose="strategy_plan",
                    provider=provider,
                    model=model,
                    mode=mode,
                    status="ok",
                    latency_ms=int((time.monotonic() - started) * 1000),
                    user_id=owner,
                    order_id=order.id,
                    input_summary=f"盯守策略 #{order.id} {summary['route']}",
                    output_summary=local_summary,
                    checks_passed=True,
                    detail={"candidate_count": candidate_count, "options": len(ladder)},
                    usage=usage,
                )
            except LLMError as exc:
                fallback_reason = str(exc)[:200]
                logger.warning("策略师云端叙述失败，使用本地策略: %s", exc)
                detail = {"fallback_reason": fallback_reason}
                unexpected = getattr(exc, "unexpected_numbers", None)
                if unexpected:
                    detail["unexpected_numbers"] = [str(item) for item in unexpected[:10]]
                invocation_id = self._record(
                    purpose="strategy_plan",
                    provider="local",
                    model="local-strategy-v1",
                    mode="fallback",
                    status="fallback",
                    latency_ms=int((time.monotonic() - started) * 1000),
                    user_id=owner,
                    order_id=order.id,
                    input_summary=f"盯守策略 #{order.id} {summary['route']}",
                    output_summary=local_summary,
                    checks_passed="事实之外的数字" not in fallback_reason,
                    detail=detail,
                    usage=getattr(exc, "usage", None),
                )
                source, provider, mode, model = "local_model", "local", "fallback", "local-strategy-v1"
        else:
            if not cloud_allowed:
                fallback_reason = "用户已开启仅本地 AI，使用本地策略模板"
            elif use_cloud and self._llm is None:
                fallback_reason = "未配置云端模型，使用本地策略模板"
            invocation_id = self._record(
                purpose="strategy_plan",
                provider="local",
                model="local-strategy-v1",
                mode="local",
                status="ok",
                latency_ms=int((time.monotonic() - started) * 1000),
                user_id=owner,
                order_id=order.id,
                input_summary=f"盯守策略 #{order.id} {summary['route']}",
                output_summary=local_summary,
                checks_passed=True,
                detail={"fallback_reason": fallback_reason, "candidate_count": candidate_count},
            )
        for option in ladder:
            if option["id"] in option_notes:
                option["ai_note"] = option_notes[option["id"]]
        return {
            "format": "wingwatch-strategy-plan-v1",
            "order_id": order.id,
            "order_target": order.target,
            "generated_at_local": utc_to_local(self._now_fn()).strftime("%Y-%m-%d %H:%M"),
            "is_estimate": True,
            "headline": local_headline,
            "summary": local_summary,
            "primary": summary,
            "current": {
                "candidate_count": candidate_count,
                "hits": current_hits,
                "hit_rate": current.get("hit_rate"),
                "min_price": current.get("min_price"),
            },
            "attribution_primary": attribution_primary,
            "relaxation_ladder": ladder,
            "backups": backups,
            "forecast": forecast_summary,
            "report_error": report_error,
            "source": source,
            "provider": provider,
            "model": model,
            "mode": mode,
            "fallback_reason": fallback_reason,
            "invocation_id": invocation_id,
            "disclaimer": DISCLAIMER,
        }

    # ---- 动态调整建议（待用户确认） ----

    def generate_adjustment(
        self,
        order_id: int,
        *,
        trigger: str = "manual",
        force: bool = False,
        user_id: str | None = None,
    ) -> dict | None:
        """基于等待体检 top 放宽生成一条待确认策略建议；证据不足时不编造，返回 None。"""
        order = self._load_order(order_id)
        if not self.enabled:
            return None
        if order.status is not OrderStatus.WATCHING:
            return None
        owner = user_id or order.user_id
        if self._wait_insight is None:
            return None
        try:
            report = self._wait_insight.build_report(order_id, trigger="strategy", persist=False)
        except Exception:  # noqa: BLE001
            logger.exception("生成策略建议时等待体检失败（忽略）: order=%s", order_id)
            return None
        history = report.get("history") or {}
        if int(history.get("candidate_count") or 0) <= 0:
            return None
        recommendations = [
            item
            for item in (report.get("recommendations") or [])
            if isinstance(item, dict)
            and item.get("patch")
            and int(item.get("delta_hits") or 0) > 0
        ]
        if not recommendations:
            return None
        top = recommendations[0]
        patch = dict(top.get("patch") or {})
        if not patch:
            return None
        now = self._now_fn()
        with self._session_factory.begin() as session:
            pending = list(
                session.scalars(
                    select(AIStrategyProposal)
                    .where(
                        AIStrategyProposal.order_id == order_id,
                        AIStrategyProposal.status == "pending",
                    )
                    .order_by(AIStrategyProposal.id.desc())
                ).all()
            )
            for existing in pending:
                if dict(existing.patch or {}) == patch:
                    if not force:
                        return proposal_out(existing)
                    break
            # 同一委托只保留最新一条待确认建议，避免堆积打扰
            for existing in pending:
                existing.status = "superseded"
                existing.resolved_at = now
            current = report.get("current") or {}
            attribution = (report.get("attribution") or {}).get("primary") or []
            primary_text = "、".join(
                f"{item.get('label')}（{item.get('count')} 次）" for item in attribution[:3]
            )
            candidate_count = int(history.get("candidate_count") or 0)
            current_hits = int(current.get("hits") or 0)
            option_hits = int(top.get("hits") or 0)
            delta_hits = int(top.get("delta_hits") or 0)
            latest_hit = top.get("latest_hit") if isinstance(top.get("latest_hit"), dict) else None
            summary = (
                f"近 {history.get('days')} 天共 {candidate_count} 条历史候选，按当前条件预计命中 "
                f"{current_hits} 次；由 AI 值守回合判断你可能需要放宽。"
                f"若「{top.get('title')}」，历史预计可命中 {option_hits} 次（+{delta_hits}）"
            )
            if latest_hit and latest_hit.get("price") is not None:
                summary += f"，最近一次命中约 ¥{latest_hit.get('price')} · {latest_hit.get('date')}"
            if primary_text:
                summary += f"。主要卡在：{primary_text}"
            summary += "。仅作历史估算，采纳后才会改单，你也可以忽略。"
            row = AIStrategyProposal(
                user_id=owner,
                order_id=order_id,
                kind="adjustment",
                status="pending",
                title=f"建议：{str(top.get('title') or '放宽条件')}"[:160],
                summary=summary[:500],
                patch=patch,
                evidence={
                    "trigger": trigger,
                    "option_id": str(top.get("id") or ""),
                    "option_title": str(top.get("title") or ""),
                    "apply_text": str(top.get("apply_text") or ""),
                    "description": str(top.get("description") or ""),
                    "current_hits": current_hits,
                    "option_hits": option_hits,
                    "delta_hits": delta_hits,
                    "candidate_count": candidate_count,
                    "history_days": history.get("days"),
                    "attribution_primary": attribution[:3],
                    "latest_hit": latest_hit,
                    "is_estimate": True,
                    "generated_by": trigger,
                },
                option_id=str(top.get("id") or "")[:64] or None,
                source="rules",
                mode="local",
                created_at=now,
            )
            session.add(row)
            session.flush()
            out = proposal_out(row)
            row_id = row.id
        # 记录本地 AI 审计（策略建议本身为规则/统计产出，标注 mode=local）
        invocation_id = self._record(
            purpose="strategy_adjustment",
            provider="local",
            model="wait-insight-whatif",
            mode="local",
            status="ok",
            latency_ms=0,
            user_id=owner,
            order_id=order_id,
            input_summary=f"策略建议 #{order_id} {order.target}",
            output_summary=out["title"],
            checks_passed=True,
            detail={"option_id": out.get("option_id"), "delta_hits": delta_hits, "trigger": trigger},
        )
        if invocation_id is not None:
            with self._session_factory.begin() as session:
                row = session.get(AIStrategyProposal, row_id)
                if row is not None:
                    row.invocation_id = invocation_id
            out["invocation_id"] = invocation_id
        return out

    def apply_option(self, order_id: int, option_id: str, *, user_id: str) -> dict:
        """用户在前端确认采纳策略师的某一项放宽阶梯：生成方案并立即按用户确认执行改单。"""
        clean = str(option_id or "").strip()
        if not clean:
            raise StrategyError("缺少要采纳的放宽项")
        plan = self.build_plan(order_id, use_cloud=False, user_id=user_id)
        option = next(
            (
                item
                for item in (plan.get("relaxation_ladder") or [])
                if str(item.get("id") or "") == clean
            ),
            None,
        )
        if option is None or not option.get("patch"):
            raise StrategyError("该放宽项已不在当前策略中，请刷新策略后重试")
        order = self._load_order(order_id)
        if order.status is not OrderStatus.WATCHING:
            raise StrategyError("委托当前不在蹲守中，无法应用放宽建议")
        now = self._now_fn()
        patch = dict(option.get("patch") or {})
        with self._session_factory.begin() as session:
            row = AIStrategyProposal(
                user_id=user_id,
                order_id=order_id,
                kind="adjustment",
                status="pending",
                title=f"应用策略放宽：{str(option.get('title') or '')}"[:160],
                summary=str(plan.get("summary") or "")[:500],
                patch=patch,
                evidence={
                    "option_id": clean,
                    "option_title": option.get("title"),
                    "description": option.get("description"),
                    "apply_text": option.get("apply_text"),
                    "hits": option.get("hits"),
                    "delta_hits": option.get("delta_hits"),
                    "latest_hit": option.get("latest_hit"),
                    "candidate_count": (plan.get("current") or {}).get("candidate_count"),
                    "is_estimate": True,
                    "generated_by": "strategy_plan_option",
                },
                option_id=clean[:64],
                source="rules",
                mode="local",
                created_at=now,
            )
            session.add(row)
            session.flush()
            row_id = row.id
            title = row.title
        invocation_id = self._record(
            purpose="strategy_adjustment",
            provider="local",
            model="wait-insight-whatif",
            mode="local",
            status="ok",
            latency_ms=0,
            user_id=user_id,
            order_id=order_id,
            input_summary=f"策略放宽采纳 #{order_id} {option.get('title')}",
            output_summary=title,
            checks_passed=True,
            detail={"option_id": clean, "delta_hits": option.get("delta_hits")},
        )
        if invocation_id is not None:
            with self._session_factory.begin() as session:
                row = session.get(AIStrategyProposal, row_id)
                if row is not None:
                    row.invocation_id = invocation_id
        return self.resolve_proposal(row_id, user_id=user_id, accept=True)

    def list_proposals(
        self,
        user_id: str | None = None,
        *,
        order_id: int | None = None,
        status: str | None = None,
        limit: int = 20,
    ) -> dict:
        limit = max(1, min(int(limit), 100))
        with self._session_factory() as session:
            stmt = (
                select(AIStrategyProposal)
                .order_by(AIStrategyProposal.id.desc())
                .limit(limit)
            )
            if user_id:
                stmt = stmt.where(AIStrategyProposal.user_id == user_id)
            if order_id is not None:
                stmt = stmt.where(AIStrategyProposal.order_id == order_id)
            if status:
                stmt = stmt.where(AIStrategyProposal.status == status)
            rows = list(session.scalars(stmt).all())
        return {"proposals": [proposal_out(row) for row in rows]}

    def resolve_proposal(
        self, proposal_id: int, *, user_id: str, accept: bool
    ) -> dict:
        with self._session_factory() as session:
            row = session.get(AIStrategyProposal, proposal_id)
            if row is None:
                raise LookupError("策略建议不存在")
            if row.user_id != user_id:
                raise StrategyPermissionError("无权处理该策略建议")
            row_id, order_id = row.id, row.order_id
            if row.status != "pending":
                raise StrategyError(f"该策略建议已处理（当前状态：{row.status}）")
        now = self._now_fn()
        if not accept:
            with self._session_factory.begin() as session:
                row = session.get(AIStrategyProposal, row_id)
                if row is None or row.status != "pending":
                    raise StrategyError("该策略建议已处理，请刷新")
                row.status = "rejected"
                row.resolved_at = now
                session.flush()
                out = proposal_out(row)
            return {"proposal": out, "accepted": False, "order": None, "changes": {}}
        if self._order_service is None:
            raise StrategyError("委托服务不可用")
        with self._session_factory() as session:
            row = session.get(AIStrategyProposal, row_id)
            if row is None or row.status != "pending":
                raise StrategyError("该策略建议已处理，请刷新")
            patch = dict(row.patch or {})
            title = row.title
            invocation_id = row.invocation_id
        try:
            order, changes = self._order_service.update_order(
                order_id,
                patch,
                text=f"采纳 AI 策略建议：{title}",
                parse_mode="ai_strategy",
            )
        except OrderEditError as exc:
            raise StrategyError(str(exc)) from exc
        with self._session_factory.begin() as session:
            row = session.get(AIStrategyProposal, row_id)
            if row is not None:
                row.status = "accepted"
                row.resolved_at = now
                session.flush()
                out = proposal_out(row)
        if self._audit is not None and invocation_id:
            self._audit.mark_adopted(invocation_id)
        if self._ws is not None:
            try:
                self._ws.push_order_update(order)
            except Exception:  # noqa: BLE001
                logger.exception("推送策略改单更新失败（忽略）")
        from app.api.serialize import order_out

        return {
            "proposal": out,
            "accepted": True,
            "order": order_out(order),
            "changes": changes,
        }

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "mode": "wait-insight what-if + forecast + alternatives + optional cloud narration",
            "disclaimer": DISCLAIMER,
        }


__all__ = [
    "WatchStrategyService",
    "StrategyError",
    "StrategyPermissionError",
    "proposal_out",
    "DISCLAIMER",
]
