"""AI 智能体领域工具集：把既有业务能力包装成可审计、受权限约束的工具。

安全约定：
- 所有查询都按 ``user_id`` 强制归属校验，绝不跨用户读取；
- ``proposal`` 类工具只返回待确认方案（不写库），由用户点击确认后才由 ``AgentService`` 执行；
- ``draft`` 类工具仅出现在受信任的机器人工作流中，只创建可撤销的 DRAFT 草稿，不激活、不付款；
- AI 绝不拥有确认决策卡、付款、取消等直接资金/终态工具。
"""

from __future__ import annotations

import logging
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.engines.order_parser import ParsedOrderSpec
from app.enums import CardStatus, OrderCategory, OrderStatus
from app.models import DecisionCard, DelegationOrder
from app.services.agent_runtime import AgentTool, AgentToolError
from app.services.ai_assistant import AIAssistantService
from app.services.clock import now_utc, shanghai_now, utc_to_local
from app.services.fare_probe_agent import FareProbeError
from app.services.itinerary import order_has_booked_trip
from app.services.order_service import (
    EDITABLE_STATUSES,
    DuplicateActiveOrderError,
    OrderService,
)
from app.services.order_validation import validate_flight_conditions
from app.services.preference_memory import PreferenceMemoryService
from app.services.price_forecast import PriceForecastError, PriceForecastService
from app.services.price_trend import build_price_trend
from app.services.reminder_assistant import ReminderAssistant, ReminderAssistantError
from app.services.shared_delegation import SharedDelegationService
from app.services.trip_planning import TripPlanningError, TripPlanningService
from app.services.wait_insight import WaitInsightError, WaitInsightService

logger = logging.getLogger(__name__)

ACTIVE_ORDER_STATUSES = (
    OrderStatus.DRAFT,
    OrderStatus.WATCHING,
    OrderStatus.TRIGGERED,
    OrderStatus.EXECUTING,
    OrderStatus.AWAITING_PAYMENT,
)


class AgentOrderSpec(ParsedOrderSpec):
    """智能体确认落库用的委托单规格：conditions 允许多程 legs 等结构化值。"""

    conditions: dict[str, Any] = Field(default_factory=dict)


@dataclass
class AgentToolDeps:
    """工具层依赖集合（由 runtime 装配，便于测试替换/注入）。"""

    session_factory: sessionmaker
    settings: Settings
    order_service: OrderService
    assistant: AIAssistantService
    parser: Any  # OrderParser
    forecast: PriceForecastService
    wait_insight: WaitInsightService
    trip_planning: TripPlanningService
    reminder_assistant: ReminderAssistant
    preferences: PreferenceMemoryService
    shared_delegation: SharedDelegationService
    share_mediator: Any = None
    history_memory: Any = None
    audit: Any = None
    fare_probe: Any = None
    watch_strategy: Any = None
    purchase_advisor: Any = None
    ai_watch: Any = None


def _int_arg(
    args: dict,
    key: str,
    *,
    required: bool = False,
    minimum: int | None = None,
    maximum: int | None = None,
) -> int | None:
    raw = args.get(key)
    if raw is None or raw == "":
        if required:
            raise AgentToolError(f"缺少参数 {key}")
        return None
    try:
        number = int(float(raw))
    except (TypeError, ValueError) as exc:
        raise AgentToolError(f"参数 {key} 必须是整数") from exc
    if minimum is not None and number < minimum:
        raise AgentToolError(f"参数 {key} 不能小于 {minimum}")
    if maximum is not None and number > maximum:
        raise AgentToolError(f"参数 {key} 不能大于 {maximum}")
    return number


def _date_text(cond: dict) -> str:
    if cond.get("date"):
        return str(cond["date"])
    if cond.get("date_start") and cond.get("date_end"):
        return f"{cond['date_start']}~{cond['date_end']}"
    return ""


def _order_brief(order: DelegationOrder) -> dict:
    cond = order.conditions or {}
    return {
        "id": order.id,
        "target": order.target,
        "category": order.category.value,
        "status": order.status.value,
        "route": cond.get("route"),
        "date": _date_text(cond),
        "back_date": cond.get("back_date"),
        "time_pref": cond.get("time_pref"),
        "direct_only": cond.get("direct_only"),
        "cabin": cond.get("cabin"),
        "airline": cond.get("airline"),
        "flight_no": cond.get("flight_no"),
        "round_trip": cond.get("round_trip") == "1",
        "budget_max": order.budget_max,
        "quantity": order.quantity,
        "valid_until_local": utc_to_local(order.valid_until).strftime("%Y-%m-%d %H:%M")
        if order.valid_until
        else None,
    }


def _order_detail(order: DelegationOrder, card: DecisionCard | None = None) -> dict:
    detail = _order_brief(order)
    detail["conditions"] = order.conditions or {}
    detail["alternatives"] = order.alternatives or []
    if card is not None:
        detail["latest_card"] = _card_brief(card)
    return detail


def _card_brief(card: DecisionCard) -> dict:
    remaining = max(0, int((card.deadline_at - now_utc()).total_seconds()))
    return {
        "id": card.id,
        "order_id": card.order_id,
        "title": card.title,
        "price": card.price,
        "ticket_price": card.ticket_price,
        "airport_fee": card.airport_fee,
        "fuel_surcharge": card.fuel_surcharge,
        "tax": card.tax,
        "passenger_breakdown": card.passenger_breakdown,
        "fare_policy": card.fare_policy,
        "quantity": card.quantity,
        "deadline_local": utc_to_local(card.deadline_at).strftime("%m-%d %H:%M"),
        "remaining_seconds": remaining,
        "alternatives": card.alternatives or [],
        "comparisons": card.comparisons or [],
        "reasons": card.reasons or [],
        "source_note": card.source_note,
        "weather": card.weather,
        "status": card.status.value,
    }


def _load_owned_order(session, user_id: str, order_id: int) -> DelegationOrder:
    order = session.get(DelegationOrder, order_id)
    if order is None or order.user_id != user_id:
        raise AgentToolError(f"委托不存在或不属于当前用户: #{order_id}")
    return order


def _spec_summary(spec: dict) -> str:
    cond = spec.get("conditions") or {}
    parts = [str(spec.get("target") or cond.get("route") or "未命名委托")]
    date_text = _date_text(cond)
    if date_text:
        parts.append(date_text)
    if spec.get("budget_max") is not None:
        parts.append(f"预算 ¥{spec['budget_max']}")
    if spec.get("quantity") is not None:
        parts.append(f"{spec['quantity']} 张")
    return " · ".join(parts)


def _parse_valid_until(value: Any) -> datetime | None:
    if value in (None, ""):
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
    if dt <= now_utc():
        return None
    return dt


def _prepare_create_spec(spec: dict, text: str) -> dict:
    """把 AI 草稿规范化为可落库的机票委托规格；条件不合法抛出 AgentToolError（原因可读）。"""
    cond = dict(spec.get("conditions") or {})
    cond = {str(key): value for key, value in cond.items()}
    cond["live_only"] = "true"
    try:
        cond = validate_flight_conditions(cond, today=shanghai_now().date())
    except ValueError as exc:
        raise AgentToolError(str(exc)) from exc

    quantity_raw = spec.get("quantity")
    quantity = 1
    if quantity_raw not in (None, ""):
        try:
            quantity = int(quantity_raw)
        except (TypeError, ValueError) as exc:
            raise AgentToolError("数量需为整数") from exc
        if not (1 <= quantity <= 99):
            raise AgentToolError("数量需在 1–99 之间")

    budget = spec.get("budget_max")
    if budget not in (None, ""):
        try:
            budget = int(budget)
        except (TypeError, ValueError) as exc:
            raise AgentToolError("预算需为整数") from exc
        if not (1 <= budget <= 10_000_000):
            raise AgentToolError("预算需在 1–10,000,000 元之间")
    else:
        budget = None

    target = str(spec.get("target") or "").strip() or str(cond.get("route") or "")
    flight_no = str(cond.get("flight_no") or "").strip()
    if not target:
        target = flight_no or "机票委托"

    valid_until = _parse_valid_until(spec.get("valid_until"))
    return {
        "target": target[:200],
        "category": "flight",
        "conditions": cond,
        "quantity": quantity,
        "budget_max": budget,
        "alternatives": [str(item)[:120] for item in (spec.get("alternatives") or [])][:6],
        "valid_until": valid_until.isoformat() if valid_until else None,
        "raw_text": str(text or "")[:500],
        "parse_mode": str(spec.get("parse_mode") or "rules"),
    }


def _make_proposal(action: str, summary: str, preview: dict, payload: dict) -> dict:
    return {
        "proposal_id": "ap_" + uuid.uuid4().hex[:12],
        "action": action,
        "summary": summary,
        "preview": preview,
        "payload": payload,
        "requires_confirmation": True,
    }


def _default_questions(missing: list[str]) -> list[str]:
    prompts = {
        "category": "目前只支持机票委托，请确认这是机票蹲守",
        "route": "出发地和目的地是哪两个城市？",
        "date": "打算哪天出发（或哪几天灵活）？",
        "quantity": "需要几张票？",
    }
    return [prompts[item] for item in missing if item in prompts] or [
        "请补充航线、日期和预算等关键条件"
    ]


_PATCH_LABELS = {
    "budget_max": "预算上限",
    "quantity": "数量",
    "valid_until": "有效期",
    "date": "出发日期",
    "date_start": "最早出发",
    "date_end": "最晚出发",
    "back_date": "回程日期",
    "time_pref": "起飞时段",
    "direct_only": "只要直飞",
    "cabin": "舱等",
    "airline": "航司",
    "flight_no": "航班号",
    "route": "航线",
    "back_route": "回程航线",
    "round_trip": "往返",
    "legs": "多程行程",
}


def _norm_title(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def build_agent_tools(deps: AgentToolDeps, *, user_id: str, channel: str = "api") -> dict[str, AgentTool]:
    """为指定用户/渠道构建工具实例（闭包绑定 user_id，确保天然按用户隔离）。"""
    sf = deps.session_factory

    # ---------- 只读工具 ----------

    def list_orders(args: dict) -> dict:
        status = str(args.get("status") or "all").strip().lower()
        limit = _int_arg(args, "limit", minimum=1, maximum=20) or 8
        with sf() as session:
            orders = list(
                session.scalars(
                    select(DelegationOrder)
                    .where(DelegationOrder.user_id == user_id)
                    .order_by(DelegationOrder.id.desc())
                ).all()
            )
        valid_statuses = {item.value for item in OrderStatus}
        if status not in ("all", "active") and status not in valid_statuses:
            raise AgentToolError(f"不支持的委托状态: {status}")
        if status == "active":
            orders = [order for order in orders if order.status in ACTIVE_ORDER_STATUSES]
        elif status != "all":
            orders = [order for order in orders if order.status.value == status]
        total = len(orders)
        rows = orders[:limit]
        return {
            "orders": [_order_brief(order) for order in rows],
            "total": total,
            "returned": len(rows),
            "scope": "仅当前用户本人的委托",
        }

    def get_order(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            card = session.scalars(
                select(DecisionCard)
                .where(DecisionCard.order_id == order_id)
                .order_by(DecisionCard.id.desc())
                .limit(1)
            ).first()
            detail = _order_detail(order, card)
        return {"order": detail, "summary": f"委托 #{detail['id']} {detail['target']}（{detail['status']}）"}

    def get_decision_card(args: dict) -> dict:
        card_id = _int_arg(args, "card_id", required=True, minimum=1)
        with sf() as session:
            card = session.get(DecisionCard, card_id)
            if card is None:
                raise AgentToolError(f"决策卡不存在: #{card_id}")
            order = session.get(DelegationOrder, card.order_id)
            if order is None or order.user_id != user_id:
                raise AgentToolError(f"决策卡不存在或不属于当前用户: #{card_id}")
            brief = _card_brief(card)
            order_brief = _order_brief(order)
        return {
            "card": brief,
            "order": order_brief,
            "summary": f"决策卡 #{brief['id']} {brief['title']} ¥{brief['price']}（{brief['status']}）",
        }

    def list_pending_cards(args: dict) -> dict:
        limit = _int_arg(args, "limit", minimum=1, maximum=10) or 5
        with sf() as session:
            rows = session.execute(
                select(DecisionCard, DelegationOrder)
                .join_from(DecisionCard, DelegationOrder)
                .where(
                    DelegationOrder.user_id == user_id,
                    DecisionCard.status == CardStatus.PENDING,
                )
                .order_by(DecisionCard.id.desc())
                .limit(limit)
            ).all()
            cards = []
            for card, order in rows:
                brief = _card_brief(card)
                brief["order_target"] = order.target
                cards.append(brief)
        return {
            "cards": cards,
            "total": len(cards),
            "summary": f"你有 {len(cards)} 张待确认决策卡"
            if cards
            else "当前没有待你确认的决策卡",
            "note": "确认决策卡必须由用户本人在倒计时内点击确认；AI 不会替你确认或购买。",
        }

    def get_price_forecast(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            target = order.target
        try:
            report = deps.forecast.build_forecast(order_id)
        except (PriceForecastError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        compact = {
            key: report.get(key)
            for key in (
                "order_id",
                "route",
                "price_basis",
                "enabled",
                "sufficient_data",
                "sample_count",
                "current_price",
                "history_low",
                "history_high",
                "history_median",
                "deal_score",
                "buy_score",
                "recommendation",
                "recommendation_label",
                "confidence",
                "trend",
                "backtest",
                "factors",
                "narrative",
                "disclaimer",
                "model",
                "source",
            )
        }
        compact["forecast_next_days"] = (report.get("forecast_next_days") or [])[:3]
        compact["order_target"] = target
        return {
            "forecast": compact,
            "summary": f"委托 #{order_id} 时机预测：{compact.get('recommendation_label')} · 评分 {compact.get('buy_score')}",
        }

    def get_wait_insight(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        days = _int_arg(args, "days", minimum=1, maximum=30)
        with sf() as session:
            _load_owned_order(session, user_id, order_id)
        try:
            report = deps.wait_insight.build_report(
                order_id, trigger="agent", days=days, persist=False
            )
        except (WaitInsightError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        compact = {
            key: report.get(key)
            for key in (
                "order_id",
                "order_target",
                "is_estimate",
                "disclaimer",
                "history",
                "waiting",
                "current",
                "attribution",
                "summary",
            )
        }
        compact["what_if"] = (report.get("what_if") or [])[:6]
        compact["combos"] = (report.get("combos") or [])[:3]
        compact["recommendations"] = (report.get("recommendations") or [])[:5]
        return {"insight": compact, "summary": str(report.get("summary") or "")[:220]}

    def get_price_trend(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        days = _int_arg(args, "days", minimum=1, maximum=30) or 7
        basis = "final" if deps.settings.flight_fare_include_fees else "ticket"
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            trend = build_price_trend(session, order, days=days, price_basis=basis)
            target = order.target
        compact = {**trend, "points": (trend.get("points") or [])[-14:]}
        return {
            "trend": compact,
            "order_target": target,
            "summary": f"委托 #{order_id} 近 {days} 天走势：最低 {compact.get('low')}，最新 {compact.get('latest')}",
        }

    def get_trip_reminder(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            _load_owned_order(session, user_id, order_id)
        try:
            payload = deps.reminder_assistant.get_reminder_payload(order_id)
        except (ReminderAssistantError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        items = [
            {
                "title": item.get("title"),
                "note": str(item.get("note") or "")[:120],
                "category": item.get("category_label"),
                "source": item.get("source"),
                "done": bool(item.get("done")),
            }
            for item in (payload.get("items") or [])
        ]
        reminder = {
            key: payload.get(key)
            for key in (
                "order_id",
                "order_target",
                "trip_dates",
                "next_trip_date",
                "next_trip_label",
                "days_left",
                "weather",
                "total",
                "done",
                "remaining",
                "schedule",
            )
        }
        reminder["items"] = items
        return {
            "reminder": reminder,
            "summary": f"委托 #{order_id} 出行清单 {payload.get('done')}/{payload.get('total')} 已准备",
        }

    def plan_trip(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        notes = str(args.get("notes") or "").strip()[:300]
        with sf() as session:
            _load_owned_order(session, user_id, order_id)
        try:
            result = deps.trip_planning.build_plan(order_id, notes=notes)
        except (TripPlanningError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        plan = result.get("plan") or {}
        compact_plan = {
            "summary": plan.get("summary"),
            "timeline": (plan.get("timeline") or [])[:8],
            "tips": (plan.get("tips") or [])[:6],
            "checklist_additions": plan.get("checklist_additions") or [],
            "weather": plan.get("weather"),
            "distance_km": plan.get("distance_km"),
            "source": plan.get("source"),
            "model": plan.get("model"),
        }
        return {
            "trip_plan": {
                "order_id": result.get("order_id"),
                "order_target": result.get("order_target"),
                "generated_at_local": result.get("generated_at_local"),
                "plan": compact_plan,
                "facts": result.get("facts"),
                "disclaimer": result.get("disclaimer"),
                "fallback_reason": result.get("fallback_reason"),
                "image_note": "智能体本轮未附带图片；如需识别截图请在行程规划弹层上传",
            },
            "summary": str(compact_plan.get("summary") or f"委托 #{order_id} 行程规划已生成"),
        }

    def get_preferences(args: dict) -> dict:
        profile = deps.preferences.get_profile(user_id)
        entries = profile.get("entries") or {}
        compact: dict[str, Any] = {}
        for key, value in entries.items():
            if isinstance(value, dict):
                compact[key] = {
                    "value": value.get("value"),
                    "label": value.get("label"),
                    "confidence": value.get("confidence"),
                    "source": value.get("source"),
                }
            else:
                compact[key] = value
        return {
            "preferences": {
                "available": bool(compact),
                "entries": compact,
                "learning_paused": profile.get("learning_paused"),
                "note": "偏好记忆只来自本人委托行为，可随时在「AI 记忆」中查看/编辑/清空",
            },
            "summary": f"已学习 {len(compact)} 项长期偏好" if compact else "暂无长期偏好记忆",
        }

    def get_share_consensus(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        try:
            share = deps.shared_delegation.get_share_for_order(order_id, user_id)
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(str(exc)) from exc
        compact = {
            "code": share.get("code"),
            "active": share.get("active"),
            "viewer_role": share.get("viewer_role"),
            "expires_at_local": share.get("expires_at_local"),
            "order_id": share.get("order_id"),
            "order_target": share.get("order_target"),
            "members": [
                {
                    "display_name": member.get("display_name"),
                    "role": member.get("role"),
                    "status": member.get("status"),
                    "budget_max": member.get("budget_max"),
                    "time_pref": member.get("time_pref"),
                    "direct_only": member.get("direct_only"),
                }
                for member in (share.get("members") or [])
            ],
            "consensus": share.get("consensus"),
            "can_apply": share.get("can_apply"),
            "disclaimer": share.get("disclaimer"),
        }
        return {"share": compact, "summary": f"共享委托 {compact.get('code')} 当前 {len(compact['members'])} 位成员"}

    def mediate_share_consensus(args: dict) -> dict:
        """AI 搭子协调员（只读）：解释冲突、成员让步影响与可执行协调建议。"""
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        if deps.share_mediator is None:
            raise AgentToolError("AI 搭子协调员未启用")
        try:
            result = deps.share_mediator.mediate(order_id=order_id, viewer_user_id=user_id)
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(str(exc)) from exc
        keys = (
            "order_id",
            "code",
            "stance",
            "stance_label",
            "headline",
            "summary",
            "member_count",
            "conflicts",
            "consensus",
            "suggested_patch",
            "member_impacts",
            "suggestions",
            "talking_points",
            "vote_status",
            "source",
            "provider",
            "model",
            "mode",
            "fallback_reason",
            "invocation_id",
            "generated_at_local",
            "disclaimer",
        )
        compact = {key: result.get(key) for key in keys}
        return {
            "mediation": compact,
            "summary": f"搭子协调：{result.get('headline') or ''}",
        }

    def search_my_history(args: dict) -> dict:
        """本地长期记忆检索（只读、按当前用户隔离、零云端调用）。"""
        query = " ".join(str(args.get("query") or "").split())[:200]
        limit = _int_arg(args, "limit", minimum=1, maximum=10) or 5
        if not query:
            raise AgentToolError("需要提供要检索的关键词或问题")
        if deps.history_memory is None:
            raise AgentToolError("本地历史记忆检索未启用")
        result = deps.history_memory.search(user_id, query, limit=limit)
        compact_results = [
            {
                "type": item.get("type"),
                "id": item.get("id"),
                "order_id": item.get("order_id"),
                "title": item.get("title"),
                "snippet": item.get("snippet"),
                "created_at_local": item.get("created_at_local"),
            }
            for item in (result.get("results") or [])
        ]
        return {
            "query": query,
            "results": compact_results,
            "count": len(compact_results),
            "searched_docs": result.get("searched_docs", 0),
            "note": result.get("note"),
            "summary": f"本地历史检索「{query}」找到 {len(compact_results)} 条相关记录",
        }

    def probe_fare_total(args: dict) -> dict:
        """AI 模拟下单核价（只读）：打开官方下单页观察费用，登录/验证码不绕过。"""
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        refresh = bool(args.get("refresh"))
        with sf() as session:
            _load_owned_order(session, user_id, order_id)
        if deps.fare_probe is None:
            raise AgentToolError("AI 模拟下单核价服务未启用")
        try:
            result = deps.fare_probe.probe_order(
                order_id, user_id=user_id, force_refresh=refresh
            )
        except (FareProbeError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        keys = (
            "order_id",
            "route",
            "date",
            "flight_no",
            "airline",
            "depart_time",
            "cabin_class",
            "ticket_price",
            "airport_fee",
            "fuel_surcharge",
            "tax",
            "price_per_person",
            "quantity",
            "total_price",
            "passenger_breakdown",
            "fare_source",
            "fare_source_label",
            "verified",
            "confidence",
            "needs_login",
            "checkout_observation",
            "ai_model",
            "fallback_reason",
            "disclaimer",
            "checked_at_local",
            "cached",
        )
        compact = {key: result.get(key) for key in keys}
        compact["evidence"] = (result.get("evidence") or [])[:3]
        compact["steps"] = (result.get("steps") or [])[:16]
        return {
            "probe": compact,
            "summary": (
                f"AI 模拟下单核价：{result.get('fare_source_label')} "
                f"¥{result.get('price_per_person')}/人，共 ¥{result.get('total_price')}"
            )[:220],
        }

    # ---------- 理解/解析工具（只生成草稿，无副作用） ----------

    def parse_order_request(args: dict) -> dict:
        text = str(args.get("text") or "").strip()[:600]
        if not text:
            raise AgentToolError("需要提供委托描述文本")
        result = deps.assistant.draft(text=text, user_id=user_id, use_preferences=True)
        draft = result.get("draft") or {}
        spec = draft.get("spec") or {}
        compact = {
            "target": spec.get("target"),
            "category": spec.get("category"),
            "conditions": spec.get("conditions"),
            "quantity": spec.get("quantity"),
            "budget_max": spec.get("budget_max"),
            "alternatives": spec.get("alternatives") or [],
            "valid_until": spec.get("valid_until"),
        }
        return {
            "draft": {
                "spec": compact,
                "source": draft.get("source"),
                "provider": draft.get("provider"),
                "model": draft.get("model"),
                "confidence": draft.get("confidence"),
                "missing_fields": draft.get("missing_fields") or [],
                "follow_up_questions": draft.get("follow_up_questions") or [],
                "preference_applied": [
                    item.get("key") if isinstance(item, dict) else str(item)
                    for item in (draft.get("preference_applied") or [])
                ],
                "reply": draft.get("reply"),
                "disclaimer": draft.get("disclaimer"),
            },
            "summary": f"解析草稿：{_spec_summary(compact)}",
        }

    # ---------- 待确认方案工具（proposal，不落库） ----------

    def propose_create_order(args: dict) -> dict:
        text = str(args.get("text") or "").strip()[:600]
        if not text:
            raise AgentToolError("需要提供委托描述文本")
        result = deps.assistant.draft(text=text, user_id=user_id, use_preferences=True)
        draft = result.get("draft") or {}
        spec = dict(draft.get("spec") or {})
        missing = list(draft.get("missing_fields") or [])
        critical = [item for item in missing if item in ("category", "route", "date")]
        if spec.get("category") != "flight":
            return {
                "needs_input": True,
                "reason": "目前只支持机票委托",
                "missing_fields": critical or ["category"],
                "questions": draft.get("follow_up_questions") or _default_questions(["category"]),
                "draft_summary": _spec_summary(spec),
                "source": draft.get("source"),
            }
        if critical or not spec.get("target"):
            fields = critical or ["route", "date"]
            return {
                "needs_input": True,
                "reason": "关键条件缺失",
                "missing_fields": fields,
                "questions": draft.get("follow_up_questions") or _default_questions(fields),
                "draft_summary": _spec_summary(spec),
                "source": draft.get("source"),
            }
        try:
            prepared = _prepare_create_spec(spec, text)
        except AgentToolError as exc:
            return {
                "needs_input": True,
                "reason": str(exc),
                "missing_fields": [],
                "questions": [f"条件需要调整：{exc}"],
                "draft_summary": _spec_summary(spec),
                "source": draft.get("source"),
            }
        summary = _spec_summary(prepared)
        proposal = _make_proposal(
            action="create_order",
            summary=f"创建委托并开始盯守：{summary}",
            preview={
                "target": prepared["target"],
                "route": prepared["conditions"].get("route"),
                "date": _date_text(prepared["conditions"]),
                "quantity": prepared["quantity"],
                "budget_max": prepared["budget_max"],
                "conditions": prepared["conditions"],
                "source": draft.get("source"),
            },
            payload={"spec": prepared},
        )
        return {
            "proposed": True,
            "proposal": proposal,
            "draft_source": draft.get("source"),
            "reply": draft.get("reply"),
            "summary": proposal["summary"],
        }

    def propose_order_update(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        text = str(args.get("text") or "").strip()[:300]
        if not text:
            raise AgentToolError("需要提供改单描述")
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            if order.status not in EDITABLE_STATUSES:
                raise AgentToolError(
                    f"委托 #{order_id} 当前状态为 {order.status.value}，不可修改；可取消后重建"
                )
            ctx = {
                "target": order.target,
                "category": order.category.value,
                "conditions": order.conditions or {},
                "quantity": order.quantity,
                "budget_max": order.budget_max,
            }
            target = order.target
            current_conditions = dict(order.conditions or {})
            current = {
                "quantity": order.quantity,
                "budget_max": order.budget_max,
                "valid_until": order.valid_until.isoformat() if order.valid_until else None,
            }
        parsed = deps.parser.parse_update(text, ctx)
        if not parsed.patch:
            return {
                "needs_input": True,
                "reason": parsed.reply or "没听出要改什么",
                "questions": ["可以这样说：预算改成 700、改到后天出发、只要直飞"],
                "order_id": order_id,
            }
        changes: dict[str, Any] = {}
        for key, value in parsed.patch.items():
            if key in current:
                old = current[key]
            else:
                old = current_conditions.get(key)
            changes[key] = [old, value]
        summary_text = parsed.reply or "、".join(
            f"{_PATCH_LABELS.get(key, key)}→{'不限' if value is None else value}"
            for key, value in parsed.patch.items()
        )
        proposal = _make_proposal(
            action="update_order",
            summary=f"修改委托 #{order_id}「{target}」：{summary_text}",
            preview={
                "order_id": order_id,
                "target": target,
                "changes": changes,
                "reply": parsed.reply,
                "parse_mode": parsed.parse_mode,
            },
            payload={
                "order_id": order_id,
                "patch": parsed.patch,
                "text": text,
                "parse_mode": parsed.parse_mode,
            },
        )
        return {"proposed": True, "proposal": proposal, "summary": proposal["summary"]}

    def propose_cancel_order(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            cancellable = order.status in ACTIVE_ORDER_STATUSES
            status_value = order.status.value
            target = order.target
        if not cancellable:
            return {
                "needs_input": True,
                "reason": f"委托 #{order_id} 当前状态为 {status_value}，不能取消",
                "questions": [],
                "order_id": order_id,
            }
        proposal = _make_proposal(
            action="cancel_order",
            summary=f"取消委托 #{order_id}「{target}」（当前状态：{status_value}）",
            preview={"order_id": order_id, "target": target, "status": status_value},
            payload={"order_id": order_id},
        )
        return {"proposed": True, "proposal": proposal, "summary": proposal["summary"]}

    def propose_activate_order(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            status_value = order.status.value
            target = order.target
            brief = _order_brief(order)
        if brief.get("status") != "draft":
            return {
                "needs_input": True,
                "reason": f"委托 #{order_id} 当前状态为 {status_value}，只有草稿可以开始盯守",
                "questions": [],
                "order_id": order_id,
            }
        proposal = _make_proposal(
            action="activate_order",
            summary=f"确认并开始盯守委托 #{order_id}「{target}」",
            preview={"order_id": order_id, "target": target, "status": status_value, "budget_max": brief.get("budget_max")},
            payload={"order_id": order_id},
        )
        return {"proposed": True, "proposal": proposal, "summary": proposal["summary"]}

    def propose_apply_share_consensus(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            target = order.target
        try:
            share = deps.shared_delegation.get_share_for_order(order_id, user_id)
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(str(exc)) from exc
        if share.get("viewer_role") != "owner":
            raise AgentToolError("只有委托发起人可以应用搭子共识")
        consensus = share.get("consensus") or {}
        if not consensus.get("needs_update"):
            return {
                "needs_input": True,
                "reason": "当前成员共识与委托条件一致，无需改单",
                "questions": [],
                "order_id": order_id,
                "consensus": consensus,
            }
        proposal = _make_proposal(
            action="apply_share_consensus",
            summary=f"按搭子共识更新委托 #{order_id}「{target}」",
            preview={
                "order_id": order_id,
                "target": target,
                "consensus": consensus,
                "advice": share.get("consensus", {}).get("advice"),
            },
            payload={"order_id": order_id},
        )
        return {"proposed": True, "proposal": proposal, "summary": proposal["summary"]}

    def propose_reminder_item(args: dict) -> dict:
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        title = " ".join(str(args.get("title") or "").split())[:60]
        note = " ".join(str(args.get("note") or "").split())[:240]
        if not title:
            raise AgentToolError("物品名称不能为空")
        with sf() as session:
            order = _load_owned_order(session, user_id, order_id)
            if not order_has_booked_trip(order):
                raise AgentToolError("仅已成交（或往返已付款程）的机票委托支持出行清单")
            target = order.target
        try:
            payload = deps.reminder_assistant.get_reminder_payload(order_id)
        except (ReminderAssistantError, LookupError) as exc:
            raise AgentToolError(str(exc)) from exc
        existing = {_norm_title(item.get("title") or "") for item in (payload.get("items") or [])}
        if _norm_title(title) in existing:
            return {
                "needs_input": True,
                "reason": f"出行清单里已有「{title}」",
                "questions": [],
                "order_id": order_id,
            }
        proposal = _make_proposal(
            action="add_reminder_item",
            summary=f"给委托 #{order_id}「{target}」的出行清单添加「{title}」",
            preview={"order_id": order_id, "target": target, "title": title, "note": note},
            payload={"order_id": order_id, "title": title, "note": note},
        )
        return {"proposed": True, "proposal": proposal, "summary": proposal["summary"]}

    # ---------- 受控草稿写入（仅机器人工作流） ----------

    def create_order_draft(args: dict) -> dict:
        text = str(args.get("text") or "").strip()[:600]
        if not text:
            raise AgentToolError("需要提供委托描述文本")
        result = deps.assistant.draft(text=text, user_id=user_id, use_preferences=True)
        draft = result.get("draft") or {}
        spec = dict(draft.get("spec") or {})
        missing = [item for item in (draft.get("missing_fields") or []) if item in ("category", "route", "date")]
        if spec.get("category") != "flight" or missing or not spec.get("target"):
            return {
                "created": False,
                "needs_input": True,
                "reason": draft.get("reply") or "关键条件缺失",
                "missing_fields": missing,
                "questions": draft.get("follow_up_questions") or _default_questions(missing),
                "draft_summary": _spec_summary(spec),
            }
        try:
            prepared = _prepare_create_spec(spec, text)
            spec_obj = AgentOrderSpec.model_validate(prepared)
            order = deps.order_service.create_from_spec(spec_obj, user_id=user_id)
        except DuplicateActiveOrderError as exc:
            return {"created": False, "error": str(exc), "reason": str(exc)}
        except AgentToolError as exc:
            return {
                "created": False,
                "needs_input": True,
                "reason": str(exc),
                "missing_fields": [],
                "questions": [f"条件需要调整：{exc}"],
            }
        reply_hint = (
            f"已创建委托草稿 #{order.id}：{order.target}\n"
            f"回复「确认 {order.id}」开始盯守；回复「取消 {order.id}」放弃。\n"
            "（AI 只做草稿与提醒，不会自动付款或下单）"
        )
        return {
            "created": True,
            "order_id": order.id,
            "target": order.target,
            "status": order.status.value,
            "reply_hint": reply_hint,
            "summary": f"已创建委托草稿 #{order.id}：{order.target}",
        }

    def get_strategy_plan(args: dict) -> dict:
        if deps.watch_strategy is None:
            raise AgentToolError("AI 策略师能力不可用")
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        with deps.session_factory() as session:
            _load_owned_order(session, user_id, order_id)
        try:
            plan = deps.watch_strategy.build_plan(order_id, use_cloud=False, user_id=user_id)
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"AI 策略师暂不可用：{str(exc)[:120]}") from exc
        ladder = [
            {
                "id": item.get("id"),
                "title": item.get("title"),
                "description": item.get("description"),
                "hits": item.get("hits"),
                "delta_hits": item.get("delta_hits"),
                "patch": item.get("patch"),
            }
            for item in (plan.get("relaxation_ladder") or [])[:3]
        ]
        return {
            "plan": {
                "headline": plan.get("headline"),
                "summary": plan.get("summary"),
                "primary": plan.get("primary"),
                "current": plan.get("current"),
                "relaxation_ladder": ladder,
                "backups": (plan.get("backups") or [])[:3],
                "source": plan.get("source"),
                "is_estimate": True,
                "disclaimer": plan.get("disclaimer"),
            },
            "summary": str(plan.get("headline") or "已生成 AI 盯守策略"),
        }

    def get_purchase_advice(args: dict) -> dict:
        if deps.purchase_advisor is None:
            raise AgentToolError("AI 购买顾问能力不可用")
        order_id = _int_arg(args, "order_id", required=True, minimum=1)
        card_id = _int_arg(args, "card_id", minimum=1)
        with deps.session_factory() as session:
            _load_owned_order(session, user_id, order_id)
        try:
            advice = deps.purchase_advisor.advice(
                order_id, card_id=card_id, user_id=user_id
            )
        except Exception as exc:  # noqa: BLE001
            raise AgentToolError(f"AI 购买顾问暂不可用：{str(exc)[:120]}") from exc
        return {
            "advice": {
                "card_id": advice.get("card_id"),
                "recommendation": advice.get("recommendation"),
                "recommendation_label": advice.get("recommendation_label"),
                "headline": advice.get("headline"),
                "summary": advice.get("summary"),
                "reasons": (advice.get("reasons") or [])[:4],
                "risks": (advice.get("risks") or [])[:4],
                "alternatives": (advice.get("alternatives") or [])[:3],
                "price_vs_budget": advice.get("price_vs_budget"),
                "source": advice.get("source"),
                "mode": advice.get("mode"),
                "disclaimer": advice.get("disclaimer"),
            },
            "summary": str(advice.get("summary") or advice.get("headline") or "已生成 AI 购买建议"),
        }

    def list_watch_logs(args: dict) -> dict:
        if deps.ai_watch is None:
            raise AgentToolError("AI 值守日志能力不可用")
        order_id = _int_arg(args, "order_id", minimum=1)
        if order_id is not None:
            with deps.session_factory() as session:
                _load_owned_order(session, user_id, order_id)
        limit = _int_arg(args, "limit", minimum=1, maximum=20) or 8
        payload = deps.ai_watch.list_logs(user_id=user_id, order_id=order_id, limit=limit)
        logs = []
        for row in payload.get("logs") or []:
            detail = row.get("detail") or {}
            logs.append(
                {
                    "id": row.get("id"),
                    "order_id": row.get("order_id"),
                    "action": row.get("action"),
                    "action_label": row.get("action_label"),
                    "summary": row.get("summary"),
                    "reason": row.get("reason"),
                    "trigger": row.get("trigger"),
                    "mode": detail.get("mode"),
                    "created_at_local": row.get("created_at_local"),
                }
            )
        return {
            "logs": logs,
            "summary": f"最近 {len(logs)} 轮 AI 值守判断（硬性命中仍由规则即时提醒）",
        }

    tools = {
        "list_orders": AgentTool(
            name="list_orders",
            description="列出当前用户自己的委托单（可按状态过滤），返回 id、目标、状态、日期、预算、数量等。",
            parameters={
                "type": "object",
                "properties": {
                    "status": {
                        "type": "string",
                        "description": "all（默认）| active（进行中）| draft | watching | triggered | executing | awaiting_payment | executed | cancelled",
                    },
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
            },
            handler=list_orders,
            kind="read",
        ),
        "get_order": AgentTool(
            name="get_order",
            description="按 id 查看当前用户某一个委托单的完整条件与最近一张决策卡。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=get_order,
            kind="read",
        ),
        "get_decision_card": AgentTool(
            name="get_decision_card",
            description="查看某张决策卡的详情（价格/截止时间/理由/竞品/退改签），用于向用户解释是否值得确认。",
            parameters={
                "type": "object",
                "properties": {"card_id": {"type": "integer", "minimum": 1}},
                "required": ["card_id"],
            },
            handler=get_decision_card,
            kind="read",
        ),
        "list_pending_cards": AgentTool(
            name="list_pending_cards",
            description="列出当前用户正在等待确认的决策卡（含价格、倒计时、理由摘要）；确认动作只能由用户本人点击。",
            parameters={
                "type": "object",
                "properties": {"limit": {"type": "integer", "minimum": 1, "maximum": 10}},
            },
            handler=list_pending_cards,
            kind="read",
        ),
        "get_price_forecast": AgentTool(
            name="get_price_forecast",
            description="对某个机票委托单做本地历史统计预测：当前价/历史低点/趋势/0-100 时机评分与建议（只读估算，不构成保证）。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=get_price_forecast,
            kind="read",
        ),
        "probe_fare_total": AgentTool(
            name="probe_fare_total",
            description=(
                "AI 模拟下单核价（只读）：读取委托真实票面价，尝试打开官方下单链接观察公开费用/登录门槛，"
                "必要时由 AI 结合页面证据与公开规则估算机场建设费/燃油附加费，返回费用来源、置信度与轨迹；"
                "绝不登录、提交订单或代付。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "refresh": {"type": "boolean", "description": "是否忽略缓存重新核价（可选）"},
                },
                "required": ["order_id"],
            },
            handler=probe_fare_total,
            kind="read",
        ),
        "get_wait_insight": AgentTool(
            name="get_wait_insight",
            description="对某个机票委托单做等待体检 / What-if 模拟：近14天为何没命中、放宽哪些条件更可能命中（只读估算）。",
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "days": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                "required": ["order_id"],
            },
            handler=get_wait_insight,
            kind="read",
        ),
        "get_price_trend": AgentTool(
            name="get_price_trend",
            description="查询某个机票委托单近 N 天（默认 7 天）的巡检最低价格走势。",
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "days": {"type": "integer", "minimum": 1, "maximum": 30},
                },
                "required": ["order_id"],
            },
            handler=get_price_trend,
            kind="read",
        ),
        "get_trip_reminder": AgentTool(
            name="get_trip_reminder",
            description="查看已成交机票委托的出行提醒清单、完成进度、天气与提醒时间表。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=get_trip_reminder,
            kind="read",
        ),
        "plan_trip": AgentTool(
            name="plan_trip",
            description="为某个机票委托单生成行程规划（时间线、天气、清单建议、地面交通提示），可附带文字备注。",
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "notes": {"type": "string", "description": "用户补充的行程备注（可选）"},
                },
                "required": ["order_id"],
            },
            handler=plan_trip,
            kind="read",
        ),
        "get_preferences": AgentTool(
            name="get_preferences",
            description="查看当前用户的长期偏好记忆（时段/直飞/航司/舱等/预算等，带证据置信度）。",
            parameters={"type": "object", "properties": {}},
            handler=get_preferences,
            kind="read",
        ),
        "get_share_consensus": AgentTool(
            name="get_share_consensus",
            description="查看某个委托的搭子共享委托状态、成员偏好与共识建议（只读）。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=get_share_consensus,
            kind="read",
        ),
        "search_my_history": AgentTool(
            name="search_my_history",
            description=(
                "本地长期记忆检索（只读、零云端）：从当前用户自己的历史委托、回执、决策卡、行程规划与会话中"
                "检索相关记录（如「上次福州飞成都什么时候」「哪次付款多少」「之前为什么取消」），返回带出处的摘要。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "检索关键词或自然语言问题（如 福州 成都 最便宜）"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["query"],
            },
            handler=search_my_history,
            kind="read",
        ),
        "mediate_share_consensus": AgentTool(
            name="mediate_share_consensus",
            description=(
                "AI 搭子协调员（只读）：读取共享委托成员偏好、最严格共识与决策卡投票，"
                "给出冲突解释、各成员需要让步的影响与可执行协调建议；不自动改单，改单仍需发起人确认。"
            ),
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=mediate_share_consensus,
            kind="read",
        ),
        "parse_order_request": AgentTool(
            name="parse_order_request",
            description="把用户一句话解析成结构化机票委托草稿并返回缺失项/追问，不落库（用于预览）。",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "用户原始委托描述"}},
                "required": ["text"],
            },
            handler=parse_order_request,
            kind="read",
        ),
        "get_strategy_plan": AgentTool(
            name="get_strategy_plan",
            description=(
                "AI 策略师（只读）：为主策略/放宽阶梯/历史备选生成盯守策略解读；"
                "命中次数均为历史 What-if 估算，改单必须用户确认。"
            ),
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=get_strategy_plan,
            kind="read",
        ),
        "get_purchase_advice": AgentTool(
            name="get_purchase_advice",
            description=(
                "AI 购买顾问（只读）：结合决策卡倒计时、价格预测、等待体检与历史备选给出"
                "时机判断/依据/风险；不确认卡片、不付款，最终由用户本人决定。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "card_id": {"type": "integer", "minimum": 1},
                },
                "required": ["order_id"],
            },
            handler=get_purchase_advice,
            kind="read",
        ),
        "list_watch_logs": AgentTool(
            name="list_watch_logs",
            description=(
                "查看当前离线委托最近的 AI 值守回合日志（静默/提醒/策略建议/澄清及依据），"
                "用于解释 AI 值守在做什么、为什么没有打扰你。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 20},
                },
            },
            handler=list_watch_logs,
            kind="read",
        ),
        "propose_create_order": AgentTool(
            name="propose_create_order",
            description="根据用户一句话生成「创建委托」待确认方案（不落库）；信息不全时返回 needs_input 与追问。",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "用户原始委托描述"}},
                "required": ["text"],
            },
            handler=propose_create_order,
            kind="proposal",
        ),
        "propose_order_update": AgentTool(
            name="propose_order_update",
            description="根据用户一句话生成「修改已有委托」待确认方案（不直接改单）；返回 patch 预览。",
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "text": {"type": "string", "description": "用户改单描述，如 预算改成700"},
                },
                "required": ["order_id", "text"],
            },
            handler=propose_order_update,
            kind="proposal",
        ),
        "propose_reminder_item": AgentTool(
            name="propose_reminder_item",
            description="为已成交机票委托的出行清单提出一个个性化补充物品（需用户确认后才会加入清单）。",
            parameters={
                "type": "object",
                "properties": {
                    "order_id": {"type": "integer", "minimum": 1},
                    "title": {"type": "string", "description": "物品名称"},
                    "note": {"type": "string", "description": "为什么需要（可选）"},
                },
                "required": ["order_id", "title"],
            },
            handler=propose_reminder_item,
            kind="proposal",
        ),
        "propose_cancel_order": AgentTool(
            name="propose_cancel_order",
            description="为进行中的委托生成「取消委托」待确认方案（需用户确认后才会取消；已成交/已取消不可取消）。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=propose_cancel_order,
            kind="proposal",
        ),
        "propose_activate_order": AgentTool(
            name="propose_activate_order",
            description="为草稿状态委托生成「确认并开始盯守」待确认方案（需用户确认后才会激活）。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=propose_activate_order,
            kind="proposal",
        ),
        "propose_apply_share_consensus": AgentTool(
            name="propose_apply_share_consensus",
            description="按搭子/家庭共享委托的成员偏好共识生成改单待确认方案（仅发起人；需用户确认后才会应用）。",
            parameters={
                "type": "object",
                "properties": {"order_id": {"type": "integer", "minimum": 1}},
                "required": ["order_id"],
            },
            handler=propose_apply_share_consensus,
            kind="proposal",
        ),
    }
    if channel == "feishu":
        tools["create_order_draft"] = AgentTool(
            name="create_order_draft",
            description="飞书对话中根据用户一句话创建可撤销的委托草稿（DRAFT，不激活、不下单），并返回单号与确认提示。",
            parameters={
                "type": "object",
                "properties": {"text": {"type": "string", "description": "用户原始委托描述"}},
                "required": ["text"],
            },
            handler=create_order_draft,
            kind="draft",
        )
    return tools


__all__ = [
    "ACTIVE_ORDER_STATUSES",
    "AgentOrderSpec",
    "AgentToolDeps",
    "build_agent_tools",
]
