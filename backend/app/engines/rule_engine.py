"""规则引擎：决定一个事件是否值得打扰用户（设计方案 §1.3 合规红线在此落地）。

通过 → reasons 说明“为什么推送给你”（决策卡展示，尽量用大白话）；
不通过 → violations 说明“为什么拦截”（BLOCKED 回执展示，答辩可现场审计）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from app.models import DelegationOrder
from app.services.clock import now_utc, utc_to_local
from app.services.fare_rules import build_fare_policy
from app.services.flight_fees import (
    passenger_fares_from_event,
    summarize_passenger_fares,
    travel_advice,
)
from app.services.trip_legs import (
    budget_scope,
    leg_budget,
    leg_for_event,
    leg_remaining,
    passenger_counts,
    passenger_mix_present,
)


class MatchLevel(str, Enum):
    """数量匹配级别。"""

    FULL = "full"
    PARTIAL = "partial"
    NONE = "none"


@dataclass(slots=True)
class RuleResult:
    passed: bool
    match_level: MatchLevel
    reasons: list[str] = field(default_factory=list)
    violations: list[str] = field(default_factory=list)


def event_available_quantity(event: dict) -> int:
    """事件可成交数量：票务 quantity / 餐厅 seats / 机票 seats。"""
    payload = event.get("payload") or {}
    value = payload.get("quantity", payload.get("seats", 0))
    return int(value or 0)


_PREF_LABEL = {"早": "早班", "午": "午间", "晚": "晚班", "红眼": "凌晨/红眼"}


class RuleEngine:
    def __init__(self, *, now_fn=None) -> None:
        self._now_fn = now_fn or now_utc

    def evaluate(self, order: DelegationOrder, event: dict) -> RuleResult:
        payload = event.get("payload") or {}
        violations: list[str] = []
        reasons: list[str] = []

        # 1. 渠道（合规：只走官方，黄牛一律拦截）
        channel = event.get("channel")
        if channel not in (order.allowed_channels or []):
            violations.append(f"来源渠道不允许: {channel}（只走官方渠道，拒绝黄牛）")
        elif channel == "official":
            reasons.append("来源是官方渠道")

        # 2. 有效期
        if self._now_fn() > order.valid_until:
            violations.append("委托单已过有效期")

        # 3. 预算（默认按张；乘客构成/总预算口径下按整单估算总价比较）
        price = payload.get("price")
        is_flight = event.get("source") == "flight"
        budget_limit = (
            leg_budget(order, leg_for_event(order, payload))
            if is_flight
            else getattr(order, "budget_max", None)
        )
        total_budget_mode = is_flight and budget_scope(order) == "total"
        effective_price = price
        if total_budget_mode:
            adults, children, infants = passenger_counts(order)
            breakdown = payload.get("passenger_fares")
            if not isinstance(breakdown, dict) or not breakdown.get("total_price"):
                breakdown = passenger_fares_from_event(
                    payload, None, adults=adults, children=children, infants=infants
                )
            effective_price = int(breakdown.get("total_price") or 0)
            if budget_limit is not None:
                if effective_price > budget_limit:
                    violations.append(
                        f"超出总预算: 估算总价 ¥{effective_price} > 上限 ¥{budget_limit}"
                    )
                else:
                    reasons.append(
                        f"{summarize_passenger_fares(breakdown)}，在你的总预算 ¥{budget_limit} 内"
                    )
            if payload.get("passenger_fares") is None:
                payload = {**payload, "passenger_fares": breakdown}
        elif price is not None and budget_limit is not None:
            if price > budget_limit:
                violations.append(f"超出预算: ¥{price} > 上限 ¥{budget_limit}")
            else:
                diff = budget_limit - price
                if diff > 0:
                    reasons.append(f"¥{price}，比你的预算 ¥{budget_limit} 还低 ¥{diff}")
                else:
                    reasons.append(f"¥{price}，正好卡在你的预算内")

        # 4. 数量（部分满足也放行，由决策卡给用户选择；含儿童/婴儿的整单不接受拆座）
        available = event_available_quantity(event)
        needed = order.quantity
        if is_flight:
            remaining = leg_remaining(order, leg_for_event(order, payload))
            if remaining > 0:
                needed = remaining
        unit = "位" if event.get("source") == "restaurant" else "张"
        if available >= needed:
            match_level = MatchLevel.FULL
            reasons.append(f"余票充足（能买 {available} {unit}，你要 {needed} {unit}）")
        elif available > 0 and is_flight and passenger_mix_present(order):
            match_level = MatchLevel.NONE
            violations.append(
                f"余票不足: 需要 {needed} 个座位（成人+儿童），当前仅 {available} {unit}，"
                "带儿童/婴儿的订单不支持拆座部分成交"
            )
        elif available > 0:
            match_level = MatchLevel.PARTIAL
            reasons.append(f"余票不多：仅剩 {available} {unit}，你要 {needed} {unit}（可以先订这些）")
        else:
            match_level = MatchLevel.NONE
            violations.append("现在没有可售的票")

        # 5. 航班信息与时段偏好（机票）
        if event.get("source") == "flight":
            flight_no = payload.get("flight_no")
            airline = payload.get("airline")
            journey = payload.get("journey_type")
            bits = []
            if airline:
                bits.append(str(airline))
            if flight_no:
                bits.append(str(flight_no))
            if journey and journey != "直达":
                bits.append(str(journey))
            duration_min = payload.get("duration_min")
            if isinstance(duration_min, (int, float)) and duration_min > 0:
                hours, minutes = divmod(int(duration_min), 60)
                bits.append(f"全程约{hours}小时{minutes}分" if hours else f"全程约{minutes}分钟")
            stops = payload.get("stops")
            if isinstance(stops, int) and stops > 0 and (not journey or journey == "直达"):
                bits.append(f"经停/中转{stops}次")
            arr_time = payload.get("arr_time")
            if arr_time:
                bits.append(f"{arr_time} 到达")
            if bits:
                reasons.append("航班 " + " ".join(bits))
            route = str(payload.get("route") or (order.conditions or {}).get("route") or "")
            if route:
                reasons.extend(travel_advice(route))
            try:
                policy = build_fare_policy(
                    {**payload, "route": route} if route else payload,
                    now_local=utc_to_local(self._now_fn()),
                )
                reasons.append(policy["summary"])
            except Exception:  # noqa: BLE001  # 退改签估算是增强信息，失败不影响主链路
                pass

        time_pref = (order.conditions or {}).get("time_pref")
        depart_time = str(payload.get("depart_time") or "")
        if time_pref and depart_time:
            windows = {"早": (5, 12), "午": (12, 16), "晚": (16, 24), "红眼": (0, 5)}
            lo, hi = windows.get(time_pref, (0, 24))
            try:
                hour = int(depart_time.split(":")[0])
            except ValueError:
                hour = -1
            if hour >= 0 and not (lo <= hour < hi):
                violations.append(f"时段不符: 偏好{time_pref}班，该航班 {depart_time} 起飞")
            elif hour >= 0:
                reasons.append(f"{depart_time} 起飞，正是你要的{_PREF_LABEL.get(time_pref, time_pref)}")

        # 6. 价格趋势（真实巡检带来的记忆：比上次便宜 / 近 7 天最低）
        trend = payload.get("trend") or {}
        trend_price = effective_price
        if isinstance(trend, dict):
            prev = trend.get("prev_price")
            if trend_price is not None and isinstance(prev, (int, float)) and trend_price < prev:
                reasons.append(
                    f"比上次通知便宜 ¥{int(prev - trend_price)}（上次 ¥{int(prev)}）"
                )
            hist_low = trend.get("hist_low")
            if trend_price is not None and isinstance(hist_low, (int, float)):
                if trend_price < hist_low:
                    reasons.append(f"打破了近 7 天最低价（之前最低 ¥{int(hist_low)}）")
                elif trend_price == hist_low:
                    reasons.append("平了近 7 天的最低价")

        return RuleResult(
            passed=not violations,
            match_level=match_level,
            reasons=reasons,
            violations=violations,
        )
