"""AI 主动守候日报（Ambient AI）：把活跃委托的隔夜状态、时机预测与建议汇总成一份有事实依据的每日简报。

可信约束：
- 只用结构化事实（本人委托、待确认决策卡、价格预测报告）生成内容，不编造价格/日期/航班；
- 云端 LLM 只负责把事实讲清楚，输出数字必须全部来自事实，否则拒绝并回退本地模板；
- 用户开启「仅本地 AI」时跳过云端，直接使用本地模板；云端不可用/超限时优雅降级；
- 同一用户同一本地日期只生成一份（幂等）；免打扰/无活跃委托不推送；
- 只给建议，不改单、不确认决策卡、不代付；每次生成写入 AI 审计。
"""

from __future__ import annotations

import json
import logging
import re
import time
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.enums import CardStatus, OrderCategory, OrderStatus
from app.models import DailyBrief, DecisionCard, DelegationOrder
from app.services.ai_audit import AIAuditService
from app.services.ai_policy import cloud_allowed_for
from app.services.clock import now_utc, utc_to_local
from app.services.llm_client import DeepSeekClient, LLMError, chat_json_with_usage

logger = logging.getLogger(__name__)

DISCLAIMER = "守候简报由 AI 基于本人委托与历史报价生成，仅作辅助建议；价格/余票/付款以飞猪官方页面为准，AI 不代付、不自动改单"

ACTIVE_STATUSES = (
    OrderStatus.DRAFT,
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
    OrderStatus.AWAITING_PAYMENT,
)

_STATUS_LABELS = {
    "draft": "草稿待激活",
    "watching": "蹲守中",
    "triggered": "有待确认决策卡",
    "executing": "执行中",
    "awaiting_payment": "待付款",
    "executed": "已成交",
    "cancelled": "已取消",
    "expired": "已过期",
}


_NUMBER_RE = re.compile(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?")
_FULLWIDTH_TRANS = str.maketrans("０１２３４５６７８９，．", "0123456789,.")


def _canonical_number(raw: str) -> str:
    """把 800.00 / 1,200 / ０ 等写法归一为同一数值字符串，避免格式差异被误判为幻觉。"""
    cleaned = raw.replace(",", "")
    try:
        value = Decimal(cleaned).normalize()
    except InvalidOperation:
        return cleaned
    if value == value.to_integral_value():
        return str(int(value))
    return format(value, "f")


def _numbers(text: str) -> set[str]:
    translated = str(text or "").translate(_FULLWIDTH_TRANS)
    return {_canonical_number(match) for match in _NUMBER_RE.findall(translated)}


def _strip_generic(text: str) -> str:
    """去掉通用时间/时长/容量（如 09:00、提前 2 小时、100ml），不当作事实数字。

    注意：金额（元）、张数、百分比、委托编号等不放行，必须来自事实。
    """
    cleaned = re.sub(r"\d{1,2}:\d{2}", " ", str(text or ""))
    cleaned = re.sub(
        r"\d+(?:,\d{3})*(?:\.\d+)?\s*(?:小时|分钟|天|ml|mL|ML|Wh|wh|cm|kg|公里|km)",
        " ",
        cleaned,
    )
    return cleaned


def _unexpected_numbers(output: dict, allowed_text: str) -> list[str]:
    allowed = _numbers(allowed_text)
    output_text = _strip_generic(json.dumps(output, ensure_ascii=False))
    extra = _numbers(output_text) - allowed
    return sorted(extra, key=lambda item: Decimal(item))


def _grounded(output: dict, allowed_text: str) -> bool:
    return not _unexpected_numbers(output, allowed_text)


def _date_text(cond: dict) -> str:
    if cond.get("date"):
        return str(cond["date"])
    if cond.get("date_start") and cond.get("date_end"):
        return f"{cond['date_start']}~{cond['date_end']}"
    return ""


class DailyBriefService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        notifier=None,
        forecast=None,
        llm: DeepSeekClient | None = None,
        audit: AIAuditService | None = None,
        ai_policy=None,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._notifier = notifier
        self._forecast = forecast
        self._llm = llm
        self._audit = audit
        self._ai_policy = ai_policy
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._settings, "ai_daily_brief_enabled", True))

    @property
    def hour(self) -> int:
        return int(getattr(self._settings, "ai_daily_brief_hour", 8) or 0)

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

    # ---- 事实收集 ----

    def _collect_orders(self, session, user_id: str) -> list[dict]:
        orders = list(
            session.scalars(
                select(DelegationOrder)
                .where(
                    DelegationOrder.user_id == user_id,
                    DelegationOrder.status.in_(ACTIVE_STATUSES),
                )
                .order_by(DelegationOrder.id.desc())
                .limit(10)
            ).all()
        )
        if not orders:
            return []
        order_ids = [order.id for order in orders]
        pending_cards: dict[int, int] = {}
        for card in session.scalars(
            select(DecisionCard).where(
                DecisionCard.order_id.in_(order_ids),
                DecisionCard.status == CardStatus.PENDING,
            )
        ).all():
            pending_cards[card.order_id] = pending_cards.get(card.order_id, 0) + 1
        facts: list[dict] = []
        for order in orders:
            cond = dict(order.conditions or {})
            item = {
                "order_id": order.id,
                "target": order.target,
                "status": order.status.value,
                "status_label": _STATUS_LABELS.get(order.status.value, order.status.value),
                "route": cond.get("route"),
                "date": _date_text(cond),
                "budget_max": order.budget_max,
                "quantity": order.quantity,
                "pending_cards": pending_cards.get(order.id, 0),
                "valid_until_local": utc_to_local(order.valid_until).strftime("%Y-%m-%d %H:%M")
                if order.valid_until
                else None,
            }
            if order.status is OrderStatus.AWAITING_PAYMENT:
                item["payment_total"] = order.payment_total
                item["payment_quantity"] = order.payment_quantity
                item["payment_deadline_local"] = (
                    utc_to_local(order.payment_deadline_at).strftime("%Y-%m-%d %H:%M")
                    if order.payment_deadline_at
                    else None
                )
            forecast_summary = None
            if order.category is OrderCategory.FLIGHT and self._forecast is not None:
                try:
                    report = self._forecast.build_forecast(order.id)
                    if report.get("sufficient_data"):
                        forecast_summary = {
                            "current_price": report.get("current_price"),
                            "history_low": report.get("history_low"),
                            "history_high": report.get("history_high"),
                            "buy_score": report.get("buy_score"),
                            "recommendation": report.get("recommendation"),
                            "recommendation_label": report.get("recommendation_label"),
                            "confidence": report.get("confidence"),
                            "sample_count": report.get("sample_count"),
                            "trend_direction": (report.get("trend") or {}).get("direction"),
                            "trend_change_pct": (report.get("trend") or {}).get("change_pct"),
                        }
                    else:
                        forecast_summary = {
                            "sufficient_data": False,
                            "sample_count": report.get("sample_count") or 0,
                        }
                except Exception:  # noqa: BLE001  # 单个委托预测失败不影响简报
                    logger.exception("生成守候简报时预测失败（忽略）: order=%s", order.id)
            item["forecast"] = forecast_summary
            item["suggestion"] = self._local_suggestion(item)
            facts.append(item)
        return facts

    @staticmethod
    def _local_suggestion(item: dict) -> str:
        status = item.get("status")
        if status == "awaiting_payment":
            return "已锁定意向价：请尽快到飞猪官方页面完成付款，超时自动释放回蹲守"
        if item.get("pending_cards"):
            return f"有 {item['pending_cards']} 张待确认决策卡，请在倒计时内由你本人确认或拒绝"
        if status == "draft":
            return "委托还是草稿：确认条件并开始盯守后才会持续巡检"
        forecast = item.get("forecast") or {}
        if forecast.get("sufficient_data"):
            rec = forecast.get("recommendation")
            if rec == "buy_now":
                return "时机评分偏高：可关注当前报价是否接近预算，必要时由你本人确认决策卡"
            if rec == "wait":
                return "时机评分偏低：可继续等待，或用等待体检查看放宽日期/时段后的历史命中"
            return "时机评分中性：保持预算提醒并继续观察价格趋势"
        if forecast:
            return "历史样本较少：继续蹲守积累报价；可考虑放宽日期/时段提高命中"
        return "继续蹲守；条件变化会在命中时生成决策卡提醒你"

    @staticmethod
    def _local_brief(order_facts: list[dict], *, brief_date: str, generated_at_local: str) -> dict:
        count = len(order_facts)
        targets = "、".join(str(item["target"])[:24] for item in order_facts[:3])
        if count > 3:
            targets += f" 等 {count} 个"
        suggestions: list[str] = []
        pending_total = sum(int(item.get("pending_cards") or 0) for item in order_facts)
        if pending_total:
            suggestions.append(f"有 {pending_total} 张待确认决策卡：请在倒计时内由你本人确认或拒绝")
        if any(item.get("status") == "awaiting_payment" for item in order_facts):
            suggestions.append("有委托已锁价待付款：请到飞猪官方页面完成付款，AI 不代付")
        if any(
            (item.get("forecast") or {}).get("recommendation") == "wait"
            or (item.get("forecast") or {}).get("sufficient_data") is False
            for item in order_facts
        ):
            suggestions.append("可打开「等待体检」查看放宽预算/日期后的历史命中，再决定是否改单")
        if not suggestions:
            suggestions.append("保持当前条件继续蹲守；命中后会生成决策卡通知你")
        headline = f"今日守候简报 · {count} 个进行中的委托"
        summary = f"你当前有 {count} 个进行中的委托（{targets}）。{suggestions[0]}。"
        return {
            "brief_date": brief_date,
            "generated_at_local": generated_at_local,
            "headline": headline,
            "summary": summary,
            "order_count": count,
            "orders": order_facts,
            "suggestions": suggestions[:3],
            "source": "local_model",
            "provider": "local",
            "model": "local-brief-v1",
            "mode": "local",
            "fallback_reason": None,
            "disclaimer": DISCLAIMER,
        }

    # ---- 云端叙述增强（严格数字事实校验） ----

    def _enhance_cloud(self, user_id: str, brief: dict, order_facts: list[dict]) -> tuple[dict, dict]:
        started = time.monotonic()
        facts_payload = {
            "brief_date": brief["brief_date"],
            "generated_at_local": brief["generated_at_local"],
            "order_count": len(order_facts),
            "pending_cards_total": sum(int(item.get("pending_cards") or 0) for item in order_facts),
            "orders": [
                {
                    "order_id": item["order_id"],
                    "target": item["target"],
                    "status": item["status"],
                    "status_label": item.get("status_label"),
                    "route": item.get("route"),
                    "date": item.get("date"),
                    "budget_max": item.get("budget_max"),
                    "quantity": item.get("quantity"),
                    "pending_cards": item.get("pending_cards"),
                    "valid_until_local": item.get("valid_until_local"),
                    "payment_total": item.get("payment_total"),
                    "payment_quantity": item.get("payment_quantity"),
                    "payment_deadline_local": item.get("payment_deadline_local"),
                    "forecast": item.get("forecast"),
                    "suggestion": item.get("suggestion"),
                }
                for item in order_facts
            ],
        }
        system_prompt = (
            "你是「望航 WingWatch」的出行守候简报助手。只能使用给定事实 JSON 中的信息，"
            "不得编造价格、日期、航班号、订单号或余票；不要声称已下单/已付款/已改单。\n"
            "只输出 JSON 对象：{\"headline\": \"一句话标题\", \"summary\": \"2-3 句摘要\", "
            "\"order_notes\": [{\"order_id\": 1, \"note\": \"该委托一句解读\"}], "
            "\"suggestions\": [\"可执行建议（最多3条）\"]}。\n"
            "注意：输出中出现的数字（金额/日期/数量/评分）必须原样来自事实 JSON，否则不要写；"
            "不要输出排名序号、无依据的百分比/评分/天数，能不用数字时用文字表述；"
            "保持简洁口语化中文，提醒用户关键动作需本人确认。"
        )
        audit_base = {
            "purpose": "daily_brief",
            "user_id": user_id,
            "input_summary": f"守候简报 {brief['brief_date']} · {len(order_facts)} 个委托",
        }
        data, usage = chat_json_with_usage(
            self._llm, system_prompt, json.dumps(facts_payload, ensure_ascii=False)
        )
        if not isinstance(data, dict):
            error = LLMError("LLM 输出格式错误（不是 JSON 对象），已拒绝")
            error.usage = usage  # type: ignore[attr-defined]
            raise error
        allowed_text = json.dumps(facts_payload, ensure_ascii=False)
        unexpected = _unexpected_numbers(data, allowed_text)
        if unexpected:
            error = LLMError("LLM 输出包含事实之外的数字，已拒绝（防幻觉）")
            error.unexpected_numbers = unexpected  # type: ignore[attr-defined]
            error.usage = usage  # type: ignore[attr-defined]
            raise error
        merged = dict(brief)
        headline = str(data.get("headline") or "").strip()[:120]
        summary = str(data.get("summary") or "").strip()[:600]
        if headline:
            merged["headline"] = headline
        if summary:
            merged["summary"] = summary
        notes = data.get("order_notes") if isinstance(data.get("order_notes"), list) else []
        note_by_id: dict[int, str] = {}
        for entry in notes:
            if not isinstance(entry, dict):
                continue
            try:
                oid = int(entry.get("order_id"))
            except (TypeError, ValueError):
                continue
            text = str(entry.get("note") or "").strip()[:300]
            if text:
                note_by_id[oid] = text
        if note_by_id:
            merged["orders"] = [
                {**item, "ai_note": note_by_id[item["order_id"]]}
                if item["order_id"] in note_by_id
                else dict(item)
                for item in order_facts
            ]
        suggestions = [str(s).strip()[:160] for s in (data.get("suggestions") or []) if str(s).strip()]
        if suggestions:
            merged["suggestions"] = suggestions[:3]
        merged.update(
            {
                "source": "cloud_llm",
                "provider": "deepseek",
                "model": getattr(self._llm, "model", self._settings.deepseek_model),
                "mode": "cloud",
                "fallback_reason": None,
            }
        )
        latency_ms = int((time.monotonic() - started) * 1000)
        invocation_id = self._record(
            **audit_base,
            provider="deepseek",
            model=merged["model"],
            mode="cloud",
            status="ok",
            latency_ms=latency_ms,
            output_summary=merged.get("summary", ""),
            checks_passed=True,
            detail={"order_count": len(order_facts), "source": "cloud_llm"},
            usage=usage,
        )
        merged["invocation_id"] = invocation_id
        return merged, {"status": "ok", "latency_ms": latency_ms}

    def _build_brief(self, user_id: str, order_facts: list[dict], *, now) -> tuple[dict, dict]:
        local_now = utc_to_local(now)
        brief_date = local_now.date().isoformat()
        generated_at_local = local_now.strftime("%Y-%m-%d %H:%M")
        brief = self._local_brief(
            order_facts, brief_date=brief_date, generated_at_local=generated_at_local
        )
        cloud_allowed = cloud_allowed_for(self._ai_policy, user_id)
        cloud_eligible = (
            self._llm is not None
            and self.enabled
            and cloud_allowed
            and self._cloud_quota_left(user_id)
        )
        started = time.monotonic()
        if cloud_eligible:
            try:
                merged, meta = self._enhance_cloud(user_id, brief, order_facts)
                return merged, meta
            except LLMError as exc:
                reason = str(exc)[:200]
                logger.warning("守候简报云端叙述失败，使用本地简报: %s", exc)
                latency_ms = int((time.monotonic() - started) * 1000)
                detail: dict = {"fallback_reason": reason, "order_count": len(order_facts)}
                unexpected = getattr(exc, "unexpected_numbers", None)
                if unexpected:
                    detail["unexpected_numbers"] = [str(item) for item in unexpected[:10]]
                invocation_id = self._record(
                    purpose="daily_brief",
                    provider="local",
                    model="local-brief-v1",
                    mode="fallback",
                    status="fallback",
                    latency_ms=latency_ms,
                    user_id=user_id,
                    input_summary=f"守候简报 {brief_date} · {len(order_facts)} 个委托",
                    output_summary=brief.get("summary", ""),
                    checks_passed="事实之外的数字" not in reason,
                    detail=detail,
                    usage=getattr(exc, "usage", None),
                )
                brief["mode"] = "fallback"
                brief["fallback_reason"] = reason
                brief["invocation_id"] = invocation_id
                return brief, {"status": "fallback", "reason": reason}
        fallback_reason = None
        if self._llm is None:
            fallback_reason = "未配置云端模型，使用本地简报"
        elif not cloud_allowed:
            fallback_reason = "用户已开启仅本地 AI，跳过云端调用"
        elif not self._cloud_quota_left(user_id):
            fallback_reason = "今日云端 AI 调用已达上限，使用本地简报"
        latency_ms = int((time.monotonic() - started) * 1000)
        invocation_id = self._record(
            purpose="daily_brief",
            provider="local",
            model="local-brief-v1",
            mode="local",
            status="ok",
            latency_ms=latency_ms,
            user_id=user_id,
            input_summary=f"守候简报 {brief_date} · {len(order_facts)} 个委托",
            output_summary=brief.get("summary", ""),
            checks_passed=True,
            detail={"fallback_reason": fallback_reason, "order_count": len(order_facts)},
        )
        brief["fallback_reason"] = fallback_reason
        brief["invocation_id"] = invocation_id
        return brief, {"status": "local"}

    # ---- 对外：生成/查询/定时 ----

    def generate_for_user(
        self,
        user_id: str,
        *,
        force: bool = False,
        persist: bool = True,
        push: bool = False,
    ) -> dict | None:
        now = self._now_fn()
        local_date = utc_to_local(now).date().isoformat()
        with self._session_factory() as session:
            if not force:
                existing = session.scalars(
                    select(DailyBrief)
                    .where(DailyBrief.user_id == user_id, DailyBrief.brief_date == local_date)
                    .limit(1)
                ).first()
                if existing is not None:
                    payload = dict(existing.payload or {})
                    payload["brief_id"] = existing.id
                    payload["cached"] = True
                    return payload
            order_facts = self._collect_orders(session, user_id)
        if not order_facts:
            return None
        brief, _meta = self._build_brief(user_id, order_facts, now=now)
        if persist:
            with self._session_factory.begin() as session:
                row = session.scalars(
                    select(DailyBrief)
                    .where(DailyBrief.user_id == user_id, DailyBrief.brief_date == local_date)
                    .limit(1)
                ).first()
                if row is None:
                    row = DailyBrief(
                        user_id=user_id,
                        brief_date=local_date,
                        source=brief.get("source") or "local_model",
                        payload=brief,
                        created_at=now,
                    )
                    session.add(row)
                else:
                    row.source = brief.get("source") or "local_model"
                    row.payload = brief
                session.flush()
                brief_id = row.id
                brief["brief_id"] = brief_id
                row.payload = brief
                session.flush()
        if push and self._notifier is not None:
            fn = getattr(self._notifier, "notify_daily_brief", None)
            if fn is not None:
                try:
                    fn(user_id, brief)
                except Exception:  # noqa: BLE001  # 推送失败不影响生成与持久化
                    logger.exception("推送守候简报失败（忽略）: user=%s", user_id)
        return brief

    def latest_for_user(self, user_id: str) -> dict | None:
        with self._session_factory() as session:
            row = session.scalars(
                select(DailyBrief)
                .where(DailyBrief.user_id == user_id)
                .order_by(DailyBrief.brief_date.desc(), DailyBrief.id.desc())
                .limit(1)
            ).first()
            if row is None:
                return None
            payload = dict(row.payload or {})
            payload["brief_id"] = row.id
            payload["source"] = row.source
            payload["stored_created_at_local"] = utc_to_local(row.created_at).strftime("%Y-%m-%d %H:%M")
            return payload

    def tick(self) -> dict:
        stats = {"generated": 0, "skipped": 0, "errors": 0}
        if not self.enabled:
            return stats
        now = self._now_fn()
        local_now = utc_to_local(now)
        if local_now.hour < self.hour:
            return stats
        local_date = local_now.date().isoformat()
        with self._session_factory() as session:
            user_ids = list(
                session.scalars(
                    select(DelegationOrder.user_id)
                    .where(DelegationOrder.status.in_(ACTIVE_STATUSES))
                    .distinct()
                ).all()
            )
            existing_users = set(
                session.scalars(
                    select(DailyBrief.user_id).where(DailyBrief.brief_date == local_date)
                ).all()
            )
        for user_id in user_ids:
            if user_id in existing_users:
                stats["skipped"] += 1
                continue
            try:
                result = self.generate_for_user(user_id, force=False, persist=True, push=True)
            except Exception:  # noqa: BLE001  # 单个用户失败不影响其他用户与清扫
                logger.exception("自动生成守候简报失败（忽略）: user=%s", user_id)
                stats["errors"] += 1
                continue
            if result is None:
                stats["skipped"] += 1
            else:
                stats["generated"] += 1
        return stats

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "hour": self.hour,
            "cloud_llm_available": self._llm is not None,
            "note": "每日定时为有活跃委托的用户生成有事实依据的守候简报，可经 Web Push/飞书/WS 推送",
        }


__all__ = ["DailyBriefService", "DISCLAIMER", "ACTIVE_STATUSES"]
