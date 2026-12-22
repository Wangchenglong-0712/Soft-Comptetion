"""退改签规则建模：舱等/票价档位 + 起飞前时间阶梯的手续费与退改成本估算。

设计原则（与项目其余估算口径一致）：
- 仅作**预算/决策参考的本地估算**，最终以航司/飞猪官方退改规则与页面为准；
- 票价档位优先使用数据源返回的 ``fare_tier``；否则按舱等/票价基础代码/退改标记推断；
- 退票手续费按票面价的比例阶梯计算，退回金额 = 实付总额 - 手续费；
- 改签成本 = 改签手续费 + 新票价差价（新票价未知时只给手续费，差价另计）；
- 特价基础档/源明确不可退改时，估算结果明确标记不可退/不可改，不编造可退金额。
"""

from __future__ import annotations

from datetime import datetime as datetime_cls

FARE_TIERS: dict[str, dict] = {
    "first_flex": {
        "label": "头等舱（灵活）",
        "refundable": True,
        "changeable": True,
        "refund_tiers": [(168, 0.05), (48, 0.10), (24, 0.20), (4, 0.30), (0, 0.50)],
        "change_tiers": [(168, 0.00), (48, 0.05), (24, 0.10), (4, 0.20), (0, 0.30)],
    },
    "business_flex": {
        "label": "商务舱（灵活）",
        "refundable": True,
        "changeable": True,
        "refund_tiers": [(168, 0.05), (48, 0.10), (24, 0.20), (4, 0.30), (0, 0.50)],
        "change_tiers": [(168, 0.00), (48, 0.05), (24, 0.10), (4, 0.20), (0, 0.30)],
    },
    "economy_full": {
        "label": "经济舱全价档",
        "refundable": True,
        "changeable": True,
        "refund_tiers": [(168, 0.05), (48, 0.10), (24, 0.20), (4, 0.30), (0, 0.50)],
        "change_tiers": [(168, 0.00), (48, 0.05), (4, 0.10), (0, 0.20)],
    },
    "economy_standard": {
        "label": "经济舱标准/折扣档",
        "refundable": True,
        "changeable": True,
        "refund_tiers": [(168, 0.10), (48, 0.20), (24, 0.30), (4, 0.50), (0, 0.70)],
        "change_tiers": [(168, 0.05), (48, 0.10), (4, 0.20), (0, 0.30)],
    },
    "economy_discount": {
        "label": "经济舱特价档",
        "refundable": True,
        "changeable": True,
        "refund_tiers": [(168, 0.30), (48, 0.50), (24, 0.70), (4, 0.90), (0, 1.00)],
        "change_tiers": [(168, 0.20), (48, 0.30), (4, 0.50), (0, 0.70)],
    },
    "basic": {
        "label": "特价基础档（不可退改）",
        "refundable": False,
        "changeable": False,
        "refund_tiers": [],
        "change_tiers": [],
    },
}
FARE_TIER_KEYS = tuple(FARE_TIERS.keys())
DISCLAIMER = "按票价档位与时间阶梯估算，最终以航司/飞猪官方退改规则为准"


def _rate_for_hours(hours_before: float, tiers: list[tuple[int, float]]) -> float | None:
    if not tiers:
        return None
    for min_hours, rate in tiers:
        if hours_before >= min_hours:
            return float(rate)
    return float(tiers[-1][1])


def infer_fare_tier(payload: dict | None) -> str:
    """票价档位：显式 fare_tier > 舱等/退改标记/票价基础代码推断。"""
    data = payload or {}
    explicit = str(data.get("fare_tier") or "").strip().lower()
    if explicit in FARE_TIERS:
        return explicit
    if data.get("refundable") is False or data.get("changeable") is False:
        return "basic"
    cabin = str(data.get("cabin_class") or "")
    if "头等" in cabin:
        return "first_flex"
    if "商务" in cabin:
        return "business_flex"
    basis = str(data.get("fare_basis") or "").strip().upper()
    if basis and basis[0] in ("Y", "F", "J", "C", "W"):
        return "economy_full"
    return "economy_standard"


def _parse_departure(payload: dict) -> datetime_cls | None:
    try:
        from datetime import date as date_cls

        day = date_cls.fromisoformat(str(payload.get("date") or "")[:10])
        raw_time = str(payload.get("depart_time") or "00:00")[:5]
        hour, minute = (int(x) for x in raw_time.split(":"))
        return datetime_cls(day.year, day.month, day.day, hour, minute)
    except (ValueError, TypeError):
        return None


def hours_before_departure(payload: dict, now_local: datetime_cls | None = None) -> float:
    dep = _parse_departure(payload)
    if dep is None:
        return 24 * 365.0  # 无起飞时刻时按“提前很久”使用最高档费率（保守示意）
    if now_local is None:
        from app.services.clock import shanghai_now

        now_local = shanghai_now()
    return max(0.0, (dep - now_local).total_seconds() / 3600.0)


def build_fare_policy(
    payload: dict | None,
    *,
    now_local: datetime_cls | None = None,
    new_ticket_price: int | None = None,
) -> dict:
    """根据航班报价与距起飞时间，估算退票手续费/实退金额与改签成本。

    返回可序列化 dict（写入决策卡 ``fare_policy``）：
    {
      "fare_tier": "economy_standard", "tier_label": "...",
      "refundable": true, "changeable": true, "hours_before_departure": 123.4,
      "refund": {"allowed": true, "rate": 0.1, "fee": 70, "refund_amount": 830},
      "change": {"allowed": true, "rate": 0.05, "fee": 35, "fare_diff": 100,
                 "total_cost": 135, "fare_diff_estimated": true},
      "summary": "...", "disclaimer": "..."
    }
    """
    data = dict(payload or {})
    ticket = data.get("ticket_price")
    if ticket is None or int(ticket) <= 0:
        ticket = int(data.get("price") or 0)
    else:
        ticket = int(ticket)
    ticket = max(0, ticket)
    airport = max(0, int(data.get("airport_fee") or 0))
    fuel = max(0, int(data.get("fuel_surcharge") or 0))
    tax = max(0, int(data.get("tax") or 0))
    total_paid = int(data.get("price") or 0) if data.get("ticket_price") is None else (
        ticket + airport + fuel + tax
    )
    if total_paid <= 0:
        total_paid = ticket + airport + fuel + tax

    tier = infer_fare_tier(data)
    tier_rule = FARE_TIERS[tier]
    hours = hours_before_departure(data, now_local)

    refundable = bool(tier_rule["refundable"]) and data.get("refundable") is not False
    changeable = bool(tier_rule["changeable"]) and data.get("changeable") is not False

    refund_rate = _rate_for_hours(hours, tier_rule["refund_tiers"])
    if refundable and refund_rate is not None:
        refund_fee = int(round(ticket * refund_rate))
        refund_amount = max(0, total_paid - refund_fee)
        refund = {
            "allowed": True,
            "rate": refund_rate,
            "fee": refund_fee,
            "refund_amount": refund_amount,
        }
    else:
        refund = {"allowed": False, "rate": None, "fee": None, "refund_amount": 0}

    change_rate = _rate_for_hours(hours, tier_rule["change_tiers"])
    if changeable and change_rate is not None:
        change_fee = int(round(ticket * change_rate))
        fare_diff: int | None = (
            max(0, int(new_ticket_price) - ticket) if new_ticket_price is not None else None
        )
        total_cost = change_fee + (fare_diff or 0)
        change = {
            "allowed": True,
            "rate": change_rate,
            "fee": change_fee,
            "fare_diff": fare_diff,
            "fare_diff_estimated": new_ticket_price is not None,
            "total_cost": total_cost,
        }
    else:
        change = {
            "allowed": False,
            "rate": None,
            "fee": None,
            "fare_diff": None,
            "fare_diff_estimated": False,
            "total_cost": None,
        }

    parts: list[str] = [f"退改签估算（{tier_rule['label']}，距起飞约 {int(hours)} 小时）："]
    if refund["allowed"]:
        parts.append(
            f"退票扣 {int(round(refund['rate'] * 100))}% 约 ¥{refund['fee']}，预计退回 ¥{refund['refund_amount']}"
        )
    else:
        parts.append("不可退票")
    parts.append("；")
    if change["allowed"]:
        diff_text = (
            f"差价 ¥{change['fare_diff']}，合计约 ¥{change['total_cost']}"
            if change["fare_diff_estimated"]
            else "票价差价按新票价另计"
        )
        parts.append(
            f"改签手续费 {int(round(change['rate'] * 100))}% 约 ¥{change['fee']}（{diff_text}）"
        )
    else:
        parts.append("不可改签")
    parts.append("。实际以官方规则为准。")
    return {
        "fare_tier": tier,
        "tier_label": tier_rule["label"],
        "refundable": refundable,
        "changeable": changeable,
        "hours_before_departure": round(hours, 1),
        "ticket_price_base": ticket,
        "total_paid": total_paid,
        "refund": refund,
        "change": change,
        "summary": "".join(parts),
        "disclaimer": DISCLAIMER,
    }


def summarize_fare_policy(policy: dict | None) -> str:
    if not isinstance(policy, dict):
        return ""
    return str(policy.get("summary") or "")
