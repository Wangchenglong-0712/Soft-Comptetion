"""决策卡生成器：把规则结果翻译成用户能秒懂的一锤定音卡片（设计方案 §4.5）。"""

from __future__ import annotations

import contextvars
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy.orm import Session

from app.engines.rule_engine import MatchLevel, RuleResult, event_available_quantity
from app.enums import CardStatus, EventType
from app.models import DelegationOrder, DecisionCard, MonitorEvent
from app.services.clock import now_utc, utc_to_local
from app.services.fare_rules import build_fare_policy
from app.services.flight_fees import passenger_fares_from_event
from app.services.trip_legs import (
    leg_for_event,
    leg_label,
    leg_remaining,
    passenger_counts,
    passenger_mix_present,
    uses_leg_progress,
)

logger = logging.getLogger(__name__)

_EVENT_TITLE = {
    EventType.REFUND: "退票出现",
    EventType.VACANCY: "空位出现",
    EventType.PRICE_DROP: "降价出现",
}

_FARE_SOURCE_LABELS = {
    "official_page": "官方下单页实测",
    "provider_final": "数据源结算价",
    "ai_estimate": "AI 模拟核价",
    "local_rule": "本地规则估算",
}

# 单次事件级别的确认窗口覆盖（如同一线程链路的演示注入），线程/协程隔离，不改全局默认窗口
_WINDOW_OVERRIDE: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "ww_confirm_window_override", default=None
)


def _md(date_str: str | None) -> str:
    """"2027-02-14" → "2月14日"。"""
    if not date_str:
        return ""
    parts = str(date_str).split("-")
    if len(parts) != 3:
        return str(date_str)
    try:
        return f"{int(parts[1])}月{int(parts[2])}日"
    except ValueError:
        return str(date_str)


class CardGenerator:
    def __init__(
        self,
        *,
        now_fn=None,
        confirm_window_minutes: int = 15,
        weather_client=None,
        intel=None,
        price_board=None,
    ) -> None:
        self._now_fn = now_fn or now_utc
        self._window = confirm_window_minutes
        self._weather = weather_client  # AmapWeatherClient | None
        self._intel = intel  # TravelIntelService | None（Open-Meteo 等免 Key 备用天气）
        self._board = price_board  # 需实现 current_prices(route, exclude, limit)

    @property
    def window(self) -> int:
        """确认窗口（分钟）。"""
        return self._window

    @window.setter
    def window(self, minutes: int) -> None:
        self._window = max(0, int(minutes))

    def bind_price_board(self, board) -> None:
        """注入同航线价格看板（MockFlightService），用于竞品对比。"""
        self._board = board

    @contextmanager
    def window_override(self, minutes: int) -> Iterator[None]:
        """在 with 块内（同一线程/上下文）临时覆盖确认窗口分钟数，退出即恢复。"""
        token = _WINDOW_OVERRIDE.set(max(0, int(minutes)))
        try:
            yield
        finally:
            _WINDOW_OVERRIDE.reset(token)

    def _effective_window(self) -> int:
        override = _WINDOW_OVERRIDE.get()
        return self._window if override is None else override

    def generate(
        self,
        session: Session,
        order: DelegationOrder,
        event_row: MonitorEvent,
        event: dict,
        rule_result: RuleResult,
    ) -> DecisionCard:
        payload = event.get("payload") or {}
        cond = order.conditions or {}
        event_type = EventType(event["type"])
        available = event_available_quantity(event)
        unit = "位" if event.get("source") == "restaurant" else "张"

        title = f"{order.target}：{_EVENT_TITLE[event_type]}！"
        if event.get("source") == "flight":
            event_date = payload.get("date")
            if uses_leg_progress(order):
                leg = leg_for_event(order, payload)
                label = leg_label(order, leg)
                if label:
                    title += f"（{label} {_md(event_date)}）"
            elif cond.get("date_start") and cond.get("date_end") and event_date:
                title += f"（{_md(event_date)} 出发）"
        if rule_result.match_level is MatchLevel.PARTIAL:
            title = f"{title}（仅剩 {available} {unit}）"

        # 成交量 = min(余量, 需求)：绝不替用户多买；往返单按当前程的剩余需求计算
        if event.get("source") == "flight":
            needed = max(1, leg_remaining(order, leg_for_event(order, payload)))
            deal_quantity = min(available, needed)
        else:
            deal_quantity = min(available, order.quantity)

        alternatives = list(order.alternatives or [])
        if rule_result.match_level is MatchLevel.PARTIAL:
            alternatives.insert(0, f"部分接受: 先要 {available} {unit}，系统继续蹲剩余")

        # 结构化竞品对比（真实源事件自带 competitors 优先；Mock 用价格看板）
        comparisons: list[dict] = []
        if event.get("source") == "flight":
            price = int(payload.get("price") or 0)
            raw_alts = list(payload.get("competitors") or [])
            if not raw_alts and self._board is not None:
                route = payload.get("route")
                if route:
                    raw_alts = self._board.current_prices(
                        route, exclude=payload.get("flight_no"), limit=2
                    )
            seen_nos = {str(payload.get("flight_no") or "")}
            for alt in raw_alts:
                alt_no = alt.get("flight_no") or ""
                if alt_no in seen_nos:
                    continue
                seen_nos.add(alt_no)
                alt_price = int(alt.get("price") or 0)
                comparison = {
                    "flight_no": alt_no,
                    "depart_time": alt.get("depart_time") or "",
                    "arr_time": alt.get("arr_time") or "",
                    "duration_min": int(alt.get("duration_min") or 0),
                    "stops": alt.get("stops"),
                    "price": alt_price,
                    "seats": int(alt.get("seats") or 0),
                    "diff": alt_price - price,
                    "airline": alt.get("airline") or "",
                    "journey_type": alt.get("journey_type") or "",
                }
                # 竞品同样是含税估算价；票面价可一并带出便于前端展示（旧事件/演示事件没有该字段）
                if alt.get("ticket_price") is not None:
                    comparison["ticket_price"] = int(alt["ticket_price"])
                comparisons.append(comparison)
                if len(comparisons) >= 2:
                    break

        # 数据来源说明（评审：AI 的信息来源清晰可查）
        source_note = "演示数据"
        if payload.get("source_type") == "real":
            checked = str(payload.get("checked_at") or "")
            source_note = f"飞猪实时价 · {checked} 查询" if checked else "飞猪实时价"
            health = payload.get("source_health")
            if health in ("healthy", "closed"):
                source_note += " · 来源正常"
            elif health in ("degraded", "open", "half_open"):
                source_note += " · 数据源异常，已降级/稍后重试"

        # 真实世界增强：出行类决策附带目的地天气预报（高德 API，可缺失；缺失时回退 Open-Meteo）
        weather = None
        if event.get("source") == "flight":
            adcode = payload.get("adcode")
            if self._weather is not None and adcode:
                weather = self._weather.forecast_brief(str(adcode), payload.get("date"))
            if weather is None and self._intel is not None and payload.get("date"):
                route_text = str(payload.get("route") or cond.get("route") or "")
                dest = route_text.split("-", 1)[1] if "-" in route_text else ""
                if dest:
                    try:
                        weather = self._intel.weather_brief(dest, str(payload.get("date")))
                    except Exception:  # noqa: BLE001 - 天气是增强项，失败忽略
                        logger.warning("决策卡备用天气查询失败（忽略）", exc_info=True)
                        weather = None

        breakdown = None
        if event.get("source") == "flight" and passenger_mix_present(order):
            adults, children, infants = passenger_counts(order)
            breakdown = payload.get("passenger_fares")
            if not isinstance(breakdown, dict) or not breakdown.get("total_price"):
                breakdown = passenger_fares_from_event(
                    payload, None, adults=adults, children=children, infants=infants
                )
            title += f"（{adults}成人" + (
                f" + {children}儿童" if children else ""
            ) + (f" + {infants}婴儿" if infants else "") + "）"

        # 真实航班的含税明细（票面价 + 机场建设费 + 燃油附加费）：price 已是含税估算价
        ticket_price = payload.get("ticket_price")
        airport_fee = payload.get("airport_fee")
        fuel_surcharge = payload.get("fuel_surcharge")
        tax = payload.get("tax")
        has_fee_breakdown = (
            event.get("source") == "flight"
            and payload.get("source_type") == "real"
            and ticket_price is not None
        )
        fare_source = None
        if event.get("source") == "flight" and payload.get("source_type") == "real":
            raw_fare_source = str(payload.get("fare_source") or "")
            if raw_fare_source in _FARE_SOURCE_LABELS:
                fare_source = raw_fare_source
                source_note = (
                    f"{source_note} · 费用：{_FARE_SOURCE_LABELS[raw_fare_source]}"
                )[:128]

        fare_policy = None
        if event.get("source") == "flight":
            try:
                fare_policy = build_fare_policy(
                    {**payload, "route": str(payload.get("route") or order.conditions.get("route") or "")},
                    now_local=utc_to_local(self._now_fn()),
                )
            except Exception:  # noqa: BLE001
                fare_policy = None

        card = DecisionCard(
            order_id=order.id,
            event_id=event_row.id,
            title=title,
            price=int(payload.get("price") or 0),
            ticket_price=int(ticket_price) if has_fee_breakdown else None,
            airport_fee=(
                int(airport_fee) if has_fee_breakdown and airport_fee is not None else None
            ),
            fuel_surcharge=(
                int(fuel_surcharge) if has_fee_breakdown and fuel_surcharge is not None else None
            ),
            tax=int(tax) if has_fee_breakdown and tax is not None else None,
            fare_source=fare_source,
            fare_policy=fare_policy,
            quantity=deal_quantity,
            passenger_breakdown=breakdown,
            deadline_at=self._now_fn() + timedelta(minutes=self._effective_window()),
            alternatives=alternatives,
            comparisons=comparisons,
            reasons=list(rule_result.reasons),
            source_note=source_note,
            weather=weather,
            status=CardStatus.PENDING,
        )
        session.add(card)
        session.flush()  # 让调用方立刻拿到 card.id
        return card
