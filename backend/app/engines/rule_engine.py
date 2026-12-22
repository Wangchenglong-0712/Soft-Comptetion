"""规则引擎：决定一个事件是否值得打扰用户（设计方案 §1.3 合规红线在此落地）。

通过 → reasons 说明“为什么推送给你”（决策卡展示，尽量用大白话）；
不通过 → violations 说明“为什么拦截”（BLOCKED 回执展示，答辩可现场审计）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from app.models import DelegationOrder
from app.services.clock import now_utc
from app.services.trip_legs import leg_budget, leg_for_event, leg_remaining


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

        # 3. 预算（单件；订单未设预算或事件无价格则跳过；多程支持按程预算覆盖）
        price = payload.get("price")
        budget_limit = (
            leg_budget(order, leg_for_event(order, payload))
            if event.get("source") == "flight"
            else getattr(order, "budget_max", None)
        )
        if price is not None and budget_limit is not None:
            if price > budget_limit:
                violations.append(f"超出预算: ¥{price} > 上限 ¥{budget_limit}")
            else:
                diff = budget_limit - price
                if diff > 0:
                    reasons.append(f"¥{price}，比你的预算 ¥{budget_limit} 还低 ¥{diff}")
                else:
                    reasons.append(f"¥{price}，正好卡在你的预算内")

        # 4. 数量（部分满足也放行，由决策卡给用户选择）
        available = event_available_quantity(event)
        needed = order.quantity
        if event.get("source") == "flight":
            remaining = leg_remaining(order, leg_for_event(order, payload))
            if remaining > 0:
                needed = remaining
        unit = "位" if event.get("source") == "restaurant" else "张"
        if available >= needed:
            match_level = MatchLevel.FULL
            reasons.append(f"余票充足（能买 {available} {unit}，你要 {needed} {unit}）")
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
        if isinstance(trend, dict):
            prev = trend.get("prev_price")
            if price is not None and isinstance(prev, (int, float)) and price < prev:
                reasons.append(f"比上次通知便宜 ¥{int(prev - price)}（上次 ¥{int(prev)}）")
            hist_low = trend.get("hist_low")
            if price is not None and isinstance(hist_low, (int, float)):
                if price < hist_low:
                    reasons.append(f"打破了近 7 天最低价（之前最低 ¥{int(hist_low)}）")
                elif price == hist_low:
                    reasons.append("平了近 7 天的最低价")

        return RuleResult(
            passed=not violations,
            match_level=match_level,
            reasons=reasons,
            violations=violations,
        )
