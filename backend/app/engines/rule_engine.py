"""规则引擎：决定一个事件是否值得打扰用户（设计方案 §1.3 合规红线在此落地）。

通过 → reasons 说明"为什么推送给你"（决策卡展示）；
不通过 → violations 说明"为什么拦截"（BLOCKED 回执展示，答辩可现场审计）。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from app.models import DelegationOrder
from app.services.clock import now_utc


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
            reasons.append("来源: 官方渠道 ✓")

        # 2. 有效期
        if self._now_fn() > order.valid_until:
            violations.append("委托单已过有效期")

        # 3. 预算（单件；订单未设预算或事件无价格则跳过）
        price = payload.get("price")
        if price is not None and order.budget_max is not None:
            if price > order.budget_max:
                violations.append(f"超出预算: ¥{price} > 上限 ¥{order.budget_max}")
            else:
                reasons.append(f"价格在预算内: ¥{price} ≤ ¥{order.budget_max}")

        # 4. 数量（部分满足也放行，由决策卡给用户选择）
        available = event_available_quantity(event)
        needed = order.quantity
        unit = "位" if event.get("source") == "restaurant" else "张"
        if available >= needed:
            match_level = MatchLevel.FULL
            reasons.append(f"数量充足: 可成交 {available} {unit}，需要 {needed} {unit}")
        elif available > 0:
            match_level = MatchLevel.PARTIAL
            reasons.append(f"数量不足: 仅剩 {available} {unit}，需要 {needed} {unit}（可部分接受）")
        else:
            match_level = MatchLevel.NONE
            violations.append("无可售数量")

        return RuleResult(
            passed=not violations,
            match_level=match_level,
            reasons=reasons,
            violations=violations,
        )
