"""决策卡生成器：把规则结果翻译成用户能秒懂的一锤定音卡片（设计方案 §4.5）。"""

from __future__ import annotations

import contextvars
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy.orm import Session

from app.engines.rule_engine import MatchLevel, RuleResult, event_available_quantity
from app.enums import CardStatus, EventType
from app.models import DelegationOrder, DecisionCard, MonitorEvent
from app.services.clock import now_utc

_EVENT_TITLE = {
    EventType.REFUND: "退票出现",
    EventType.VACANCY: "空位出现",
    EventType.PRICE_DROP: "降价出现",
}

# 单次事件级别的确认窗口覆盖（如同一线程链路的演示注入），线程/协程隔离，不改全局默认窗口
_WINDOW_OVERRIDE: contextvars.ContextVar[int | None] = contextvars.ContextVar(
    "w4u_confirm_window_override", default=None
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
        price_board=None,
    ) -> None:
        self._now_fn = now_fn or now_utc
        self._window = confirm_window_minutes
        self._weather = weather_client  # AmapWeatherClient | None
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
            if cond.get("round_trip") and cond.get("back_date"):
                leg = payload.get("leg")
                if not leg:
                    leg = "back" if event_date == cond.get("back_date") else "out"
                leg_text = "回程" if leg == "back" else "去程"
                title += f"（{leg_text} {_md(event_date)}）"
            elif cond.get("date_start") and cond.get("date_end") and event_date:
                title += f"（{_md(event_date)} 出发）"
        if rule_result.match_level is MatchLevel.PARTIAL:
            title = f"{title}（仅剩 {available} {unit}）"

        # 成交量 = min(余量, 需求)：绝不替用户多买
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
                comparisons.append(
                    {
                        "flight_no": alt_no,
                        "depart_time": alt.get("depart_time") or "",
                        "price": alt_price,
                        "seats": int(alt.get("seats") or 0),
                        "diff": alt_price - price,
                        "airline": alt.get("airline") or "",
                        "journey_type": alt.get("journey_type") or "",
                    }
                )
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

        # 真实世界增强：出行类决策附带目的地天气预报（高德 API，可缺失）
        weather = None
        if self._weather is not None and event.get("source") == "flight":
            adcode = payload.get("adcode")
            if adcode:
                weather = self._weather.forecast_brief(str(adcode), payload.get("date"))

        card = DecisionCard(
            order_id=order.id,
            event_id=event_row.id,
            title=title,
            price=int(payload.get("price") or 0),
            quantity=deal_quantity,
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
