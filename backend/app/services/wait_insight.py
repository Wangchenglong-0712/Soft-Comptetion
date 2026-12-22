"""等待洞察 / What-if 条件松弛建议（W3 创新点 12，v1）。

回答三个问题：
1. 为什么还没蹲到？——基于近 N 天本地历史报价（航班报价快照 + 最低价快照 + 历史事件），
   逐条规则（预算/日期/直飞/时段/航司/余票/舱等/航班号）统计“被卡次数”与最近一次被卡样本；
2. 放宽什么条件更容易蹲到？——单变量（预算 +5%/+10%/近 7 天最低、日期 ±1/窗口扩容、
   直飞→中转、时段/航司/舱等/航班号放宽）与组合模拟，给出历史预计命中次数与最近一次命中；
3. 怎么落地？——只读估算，绝不自动改单；用户确认后通过既有改单接口（OrderService.update_order）
   应用建议 patch。文案明确“基于历史估算，不构成保证”。

所有计算在本地确定性完成，不依赖外部数据源；自动触发（24h 无命中 / 起飞前 1–2 天）由 Sweeper
的 after_sweep 钩子调用 tick()，通过 WS `insight` 消息推送给本人（管理员端同步可见）。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date as date_cls
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.engines.rule_engine import RuleEngine
from app.enums import EventSource, OrderCategory, OrderStatus, ReceiptAction
from app.models import (
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    InsightReport,
    MonitorEvent,
    Receipt,
)
from app.services.clock import now_utc, utc_to_local
from app.services.flight_fees import PRICE_BASIS_FINAL
from app.services.price_history import airline_matches

logger = logging.getLogger(__name__)

DISCLAIMER = "基于历史估算，不构成保证（实际价格与余票以官方渠道为准）"
_FAR_FUTURE = datetime(9999, 1, 1)
_RULE_ENGINE = RuleEngine(now_fn=lambda: _FAR_FUTURE)
_MAX_WINDOW_DAYS = 14
_CONDITION_KEYS = {
    "date", "date_start", "date_end", "time_pref", "direct_only", "cabin",
    "airline", "flight_no", "route", "back_date", "back_route", "round_trip",
}
_RULE_ORDER = ("budget", "date", "direct", "time", "airline", "seats", "cabin", "flight_no")
_RULE_LABELS = {
    "budget": "预算",
    "date": "日期",
    "direct": "直飞/中转",
    "time": "时段",
    "airline": "航司",
    "seats": "余票",
    "cabin": "舱等",
    "flight_no": "航班号",
}
_TIME_LABELS = {"早": "早班", "午": "午间", "晚": "晚班", "红眼": "凌晨/红眼"}
_CABIN_CN = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}


class WaitInsightError(ValueError):
    """委托单不支持等待洞察（如非机票委托）。"""


@dataclass(frozen=True)
class HistoryCandidate:
    route: str
    date: str
    price: int
    flight_no: str = ""
    airline: str = ""
    journey_type: str = ""
    depart_time: str = ""
    cabin_class: str = ""
    seats: int | None = None
    source: str = "price_snapshot"
    observed_at: datetime = _FAR_FUTURE

    def to_hit_dict(self) -> dict:
        return {
            "route": self.route,
            "date": self.date,
            "price": self.price,
            "flight_no": self.flight_no,
            "airline": self.airline,
            "journey_type": self.journey_type,
            "depart_time": self.depart_time,
            "cabin_class": self.cabin_class,
            "seats": self.seats,
            "source": self.source,
            "observed_at": self.observed_at.isoformat(),
        }


@dataclass
class Scenario:
    target: str
    conditions: dict
    budget_max: int | None
    quantity: int


@dataclass
class _OrderView:
    """RuleEngine.evaluate 所需的最小委托单视图（历史回溯不受有效期限制）。"""

    target: str
    conditions: dict
    budget_max: int | None
    quantity: int
    allowed_channels: list
    valid_until: datetime = _FAR_FUTURE


# ---------- 基础工具 ----------


def _to_int(value) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _parse_date(value) -> date_cls | None:
    if not value:
        return None
    try:
        return date_cls.fromisoformat(str(value))
    except ValueError:
        return None


def _md(date_str: str | None) -> str:
    d = _parse_date(date_str)
    if d is None:
        return str(date_str or "")
    return f"{d.month}月{d.day}日"


def _routes(scenario: Scenario) -> list[str]:
    cond = scenario.conditions or {}
    routes: list[str] = []
    raw_legs = cond.get("legs")
    if isinstance(raw_legs, list):
        for item in raw_legs:
            if isinstance(item, dict) and item.get("route"):
                value = str(item["route"]).strip()
                if value and value not in routes:
                    routes.append(value)
    for raw in (cond.get("route"), cond.get("back_route")):
        if raw:
            value = str(raw).strip()
            if value and value not in routes:
                routes.append(value)
    if not routes and scenario.target and "-" in scenario.target:
        routes.append(scenario.target.strip())
    return routes


def _date_in_base_conditions(cond: dict, date_str: str) -> bool:
    if cond.get("date"):
        return date_str == str(cond["date"])
    start, end = cond.get("date_start"), cond.get("date_end")
    if start and end:
        return str(start) <= date_str <= str(end)
    return True


def _route_date_status(cond: dict, target: str, cand: HistoryCandidate) -> tuple[bool, bool]:
    """返回 (route_matches, date_allowed)；多程/往返按各程航线+日期分别判定。"""
    cond = cond or {}
    raw_legs = cond.get("legs")
    if isinstance(raw_legs, list) and len(raw_legs) >= 2:
        for item in raw_legs:
            if not isinstance(item, dict):
                continue
            if str(item.get("route") or "") != cand.route:
                continue
            if item.get("date"):
                if cand.date == str(item["date"]):
                    return True, True
                continue
            start, end = item.get("date_start"), item.get("date_end")
            if start and end and str(start) <= cand.date <= str(end):
                return True, True
            if not start and not end:
                return True, True
        return False, False
    main_route = str(cond.get("route") or "").strip()
    if not main_route and target and "-" in target:
        main_route = target.strip()
    back_route = str(cond.get("back_route") or "").strip()
    if back_route and cand.route == back_route:
        back_date = cond.get("back_date")
        if back_date:
            return True, cand.date == str(back_date)
        start, end = cond.get("back_date_start"), cond.get("back_date_end")
        if start and end:
            return True, str(start) <= cand.date <= str(end)
        return True, True
    if main_route and cand.route == main_route:
        return True, _date_in_base_conditions(cond, cand.date)
    return False, False


def _apply_patch(base: Scenario, patch: dict) -> Scenario:
    """在 Scenario 上应用改单 patch（与 OrderService.update_order 的日期互斥语义一致）。"""
    cond = dict(base.conditions or {})
    budget = base.budget_max
    quantity = base.quantity
    p = dict(patch or {})
    if "budget_max" in p:
        budget = _to_int(p["budget_max"]) if p["budget_max"] is not None else None
    if "quantity" in p and p["quantity"] is not None:
        quantity = _to_int(p["quantity"]) or quantity
    has_single = p.get("date") not in (None, "")
    has_window = bool(p.get("date_start")) and bool(p.get("date_end"))
    if has_single and "date_start" not in p and "date_end" not in p:
        p.setdefault("date_start", None)
        p.setdefault("date_end", None)
    elif has_window and "date" not in p:
        p["date"] = None
    for key, value in p.items():
        if key not in _CONDITION_KEYS:
            continue
        if value is None:
            cond.pop(key, None)
        else:
            cond[key] = str(value)
    return Scenario(target=base.target, conditions=cond, budget_max=budget, quantity=quantity)


def _evaluate_candidate(scenario: Scenario, cand: HistoryCandidate) -> list[str]:
    """按统一规则评估一条历史候选，返回未通过的规则键（有序、确定性）。"""
    cond = scenario.conditions or {}
    route_ok, date_ok = _route_date_status(cond, scenario.target, cand)
    if not route_ok:
        return ["route"]
    blocked: set[str] = set()
    if not date_ok:
        blocked.add("date")

    seats = cand.seats if cand.seats is not None else max(int(scenario.quantity or 1), 1)
    event = {
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": cand.flight_no,
            "route": cand.route,
            "date": cand.date,
            "price": cand.price,
            "seats": seats,
            "depart_time": cand.depart_time,
            "airline": cand.airline,
            "journey_type": cand.journey_type,
            "cabin_class": cand.cabin_class,
        },
    }
    view = _OrderView(
        target=scenario.target,
        conditions=cond,
        budget_max=scenario.budget_max,
        quantity=int(scenario.quantity or 1),
        allowed_channels=["official"],
    )
    result = _RULE_ENGINE.evaluate(view, event)
    for violation in result.violations:
        if violation.startswith("超出预算"):
            blocked.add("budget")
        elif "可售的票" in violation:
            blocked.add("seats")
        elif violation.startswith("时段不符"):
            blocked.add("time")

    # 以下筛选与 RealFlightPoller 的偏好过滤口径一致；历史快照缺少某属性时视为“未知”
    # （不因旧数据字段缺失而误判为被该规则卡住），有值时严格判定。
    if cond.get("direct_only") == "true" and cand.journey_type and cand.journey_type != "直达":
        blocked.add("direct")
    want_airline = str(cond.get("airline") or "")
    if want_airline and cand.airline:
        if not airline_matches(want_airline, cand.airline):
            blocked.add("airline")
    cabin_cn = _CABIN_CN.get(str(cond.get("cabin") or ""))
    if cabin_cn and cand.cabin_class and cabin_cn not in cand.cabin_class:
        blocked.add("cabin")
    wanted_flights = {
        token.strip().upper()
        for token in str(cond.get("flight_no") or "").split(",")
        if token.strip()
    }
    if wanted_flights and cand.flight_no and cand.flight_no.upper() not in wanted_flights:
        blocked.add("flight_no")
    return [key for key in _RULE_ORDER if key in blocked]


def _latest(candidates: list[HistoryCandidate]) -> HistoryCandidate | None:
    if not candidates:
        return None
    return max(
        candidates,
        key=lambda c: (c.observed_at, c.route, c.date, c.flight_no, c.price),
    )


# ---------- 历史候选集 ----------


def collect_history(
    session: Session,
    routes: list[str],
    since: datetime,
    *,
    price_basis: str = PRICE_BASIS_FINAL,
) -> list[HistoryCandidate]:
    """从航班报价快照 + 价格快照 + 历史事件构造去重后的历史候选集。

    只纳入与当前价格口径一致的数据（默认 final=含税估算价）：
    - 快照按 price_basis 过滤（旧库里按票面价记录的 ticket 行不混入）；
    - 航班事件中，真实来源但缺少含税明细（ticket_price）的旧事件在 final 口径下跳过；
      Mock/演示事件无税费概念，视为可比口径保留。
    """
    if not routes:
        return []
    candidates: list[HistoryCandidate] = []
    # 跨来源去重键：同航线/日期/航班号/价格/观察日视为同一次观测（优先保留属性最全的报价明细）
    seen_cross_source: set[tuple] = set()
    seen_offer_exact: set[tuple] = set()

    def coarse_key(candidate: HistoryCandidate) -> tuple:
        return (
            candidate.route,
            candidate.date,
            candidate.flight_no,
            int(candidate.price),
            candidate.observed_at.date().isoformat(),
        )

    def add(candidate: HistoryCandidate) -> None:
        if not candidate.route or not candidate.date or candidate.price is None:
            return
        candidates.append(candidate)

    # 1) 报价明细快照（属性最全，优先）
    offers = session.scalars(
        select(FlightOfferSnapshot)
        .where(
            FlightOfferSnapshot.route.in_(routes),
            FlightOfferSnapshot.observed_at >= since,
            FlightOfferSnapshot.price_basis == price_basis,
        )
        .order_by(FlightOfferSnapshot.observed_at.desc(), FlightOfferSnapshot.id.desc())
    ).all()
    for row in offers:
        if row.price is None or int(row.price) <= 0:
            continue
        candidate = HistoryCandidate(
            route=row.route,
            date=str(row.date or ""),
            price=int(row.price),
            flight_no=str(row.flight_no or ""),
            airline=str(row.airline or ""),
            journey_type=str(row.journey_type or ""),
            depart_time=str(row.depart_time or ""),
            cabin_class=str(row.cabin_class or ""),
            seats=row.seats,
            source="offer_snapshot",
            observed_at=row.observed_at,
        )
        coarse = coarse_key(candidate)
        exact = coarse + (
            candidate.airline,
            candidate.journey_type,
            candidate.depart_time,
            candidate.cabin_class,
            candidate.seats,
        )
        if exact in seen_offer_exact:
            continue
        seen_offer_exact.add(exact)
        seen_cross_source.add(coarse)
        add(candidate)

    # 2) 最低价快照（旧库/旧数据也兼容；仅有价格、航班号与日期）
    snapshots = session.scalars(
        select(FlightPriceSnapshot)
        .where(
            FlightPriceSnapshot.route.in_(routes),
            FlightPriceSnapshot.checked_at >= since,
            FlightPriceSnapshot.price_basis == price_basis,
        )
        .order_by(FlightPriceSnapshot.checked_at.desc(), FlightPriceSnapshot.id.desc())
    ).all()
    for row in snapshots:
        if row.min_price is None or int(row.min_price) <= 0:
            continue
        candidate = HistoryCandidate(
            route=row.route,
            date=str(row.date or ""),
            price=int(row.min_price),
            flight_no=str(row.flight_no or ""),
            source="price_snapshot",
            observed_at=row.checked_at,
        )
        coarse = coarse_key(candidate)
        if coarse in seen_cross_source:
            continue
        seen_cross_source.add(coarse)
        add(candidate)

    # 3) 历史事件（含 Mock 注入、演示预置与被拦截事件）
    events = session.scalars(
        select(MonitorEvent)
        .where(
            MonitorEvent.source == EventSource.FLIGHT,
            MonitorEvent.occurred_at >= since,
        )
        .order_by(MonitorEvent.occurred_at.desc(), MonitorEvent.id.desc())
    ).all()
    route_set = set(routes)
    for event in events:
        payload = event.payload or {}
        if (
            price_basis == PRICE_BASIS_FINAL
            and str(payload.get("source_type") or "") == "real"
            and payload.get("ticket_price") is None
        ):
            continue  # 旧版真实事件只含票面价：与含税口径不可比，跳过
        route = str(payload.get("route") or "").strip()
        if not route or route not in route_set:
            continue
        price = _to_int(payload.get("price"))
        date_str = str(payload.get("date") or "")
        if price is None or price <= 0 or not date_str:
            continue
        seats_raw = payload.get("seats", payload.get("quantity"))
        candidate = HistoryCandidate(
            route=route,
            date=date_str,
            price=price,
            flight_no=str(payload.get("flight_no") or ""),
            airline=str(payload.get("airline") or ""),
            journey_type=str(payload.get("journey_type") or ""),
            depart_time=str(payload.get("depart_time") or ""),
            cabin_class=str(payload.get("cabin_class") or ""),
            seats=_to_int(seats_raw) if seats_raw is not None else None,
            source="event",
            observed_at=event.occurred_at,
        )
        coarse = coarse_key(candidate)
        if coarse in seen_cross_source:
            continue
        seen_cross_source.add(coarse)
        add(candidate)

    candidates.sort(
        key=lambda c: (c.observed_at, c.route, c.date, c.flight_no, c.price),
        reverse=True,
    )
    return candidates


def _simulate(
    scenario: Scenario, candidates: list[HistoryCandidate]
) -> dict:
    matched = [c for c in candidates if not _evaluate_candidate(scenario, c)]
    latest = _latest(matched)
    return {
        "hits": len(matched),
        "latest_hit": latest.to_hit_dict() if latest is not None else None,
        "min_price": min((c.price for c in matched), default=None),
    }


# ---------- 服务 ----------


class WaitInsightService:
    def __init__(
        self,
        session_factory: sessionmaker,
        notifier=None,
        *,
        enabled: bool = True,
        history_days: int = 14,
        no_hit_hours: float = 24.0,
        pre_departure_days: int = 2,
        price_basis: str = PRICE_BASIS_FINAL,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._notifier = notifier
        self._enabled = enabled
        self._history_days = max(1, int(history_days))
        self._no_hit_hours = max(1.0, float(no_hit_hours))
        self._pre_departure_days = max(0, int(pre_departure_days))
        # 历史报价口径：final=含税估算价（默认）；ticket=仅票面价（关闭含税开关时）
        self._price_basis = price_basis
        self._now_fn = now_fn or now_utc

    @property
    def enabled(self) -> bool:
        return self._enabled

    # ---- 报告生成 ----

    def build_report(
        self,
        order_id: int,
        *,
        trigger: str = "manual",
        days: int | None = None,
        persist: bool = True,
    ) -> dict:
        now = self._now_fn()
        window_days = max(1, min(int(days or self._history_days), 30))
        with self._session_factory.begin() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category is not OrderCategory.FLIGHT:
                raise WaitInsightError("仅机票委托单支持等待洞察 / What-if 模拟")

            base = Scenario(
                target=order.target,
                conditions=dict(order.conditions or {}),
                budget_max=order.budget_max,
                quantity=order.quantity,
            )
            routes = _routes(base)
            since = now - timedelta(days=window_days)
            candidates = collect_history(
                session, routes, since, price_basis=self._price_basis
            )

            report = self._compose_report(
                order, base, candidates, now=now, trigger=trigger, days=window_days
            )
            if persist:
                row = InsightReport(
                    order_id=order.id,
                    trigger=trigger,
                    payload=report,
                    created_at=now,
                )
                session.add(row)
                session.flush()
                report["report_id"] = row.id
                row.payload = report
                session.flush()
        return report

    def _compose_report(
        self,
        order: DelegationOrder,
        base: Scenario,
        candidates: list[HistoryCandidate],
        *,
        now: datetime,
        trigger: str,
        days: int,
    ) -> dict:
        routes = _routes(base)
        baseline = _simulate(base, candidates)
        baseline_hits = baseline["hits"]

        # ---- 未命中归因（逐规则） ----
        counts = {key: 0 for key in _RULE_ORDER}
        latest_by_rule: dict[str, HistoryCandidate | None] = {key: None for key in _RULE_ORDER}
        primary_counts = {key: 0 for key in _RULE_ORDER}
        blocked_samples: list[tuple[HistoryCandidate, list[str]]] = []
        for cand in candidates:
            blocked = _evaluate_candidate(base, cand)
            if not blocked:
                continue
            blocked_samples.append((cand, blocked))
            for dim in blocked:
                counts[dim] += 1
                current = latest_by_rule[dim]
                if current is None or (cand.observed_at, cand.route, cand.date, cand.flight_no, cand.price) > (
                    current.observed_at, current.route, current.date, current.flight_no, current.price
                ):
                    latest_by_rule[dim] = cand
            primary_counts[blocked[0]] += 1

        rules: dict[str, dict] = {}
        for key in _RULE_ORDER:
            latest = latest_by_rule[key]
            count = counts[key]
            latest_dict = latest.to_hit_dict() if latest is not None else None
            message = ""
            if count > 0 and latest_dict is not None:
                message = (
                    f"{_RULE_LABELS[key]}拦下 {count} 次；最近一次："
                    f"¥{latest_dict['price']} · {latest_dict['date']}"
                    + (f" · {latest_dict['flight_no']}" if latest_dict.get("flight_no") else "")
                )
            rules[key] = {
                "key": key,
                "label": _RULE_LABELS[key],
                "blocked_count": count,
                "latest": latest_dict,
                "message": message,
            }
        primary = [
            {"key": key, "label": _RULE_LABELS[key], "count": primary_counts[key]}
            for key in sorted(
                (k for k in _RULE_ORDER if primary_counts[k] > 0),
                key=lambda k: (-primary_counts[k], _RULE_ORDER.index(k)),
            )
        ]
        last_blocked = None
        if blocked_samples:
            cand, blocked = max(
                blocked_samples,
                key=lambda item: (
                    item[0].observed_at,
                    item[0].route,
                    item[0].date,
                    item[0].flight_no,
                    item[0].price,
                ),
            )
            last_blocked = {
                **cand.to_hit_dict(),
                "blocked_by": blocked,
                "blocked_labels": [_RULE_LABELS.get(key, key) for key in blocked],
            }
        attribution = {
            "total_candidates": len(candidates),
            "matched_count": baseline_hits,
            "blocked_count": len(candidates) - baseline_hits,
            "rules": rules,
            "primary": primary,
            "last_blocked": last_blocked,
        }

        # ---- What-if：单变量模拟 ----
        singles: list[dict] = []
        priority = {"value": 0}

        def add_single(
            sid: str,
            dimension: str,
            title: str,
            description: str,
            patch: dict,
            apply_text: str,
            *,
            applicable: bool = True,
            tags: list[str] | None = None,
        ) -> None:
            priority["value"] += 1
            sim = _simulate(_apply_patch(base, patch), candidates)
            singles.append(
                {
                    "id": sid,
                    "dimension": dimension,
                    "title": title,
                    "description": description,
                    "patch": patch,
                    "apply_text": apply_text,
                    "applicable": bool(applicable),
                    "is_combo": False,
                    "tags": tags or [dimension],
                    "hits": sim["hits"],
                    "hit_count": sim["hits"],
                    "delta_hits": sim["hits"] - baseline_hits,
                    "latest_hit": sim["latest_hit"],
                    "min_price": sim["min_price"],
                    "is_estimate": True,
                    "_priority": priority["value"],
                }
            )

        cond = base.conditions or {}
        # 1) 预算：+5% / +10% / 近 7 天最低
        if base.budget_max is not None:
            budget = int(base.budget_max)
            # 用整数运算做“上浮 5%/10% 后向上取整到元”，避免 800×1.1=880.0000001 → 881
            up5 = (budget * 105 + 99) // 100
            up10 = (budget * 110 + 99) // 100
            seen_budgets: set[int] = set()
            if up5 > budget:
                add_single(
                    "budget_up_5",
                    "budget",
                    "预算上浮 5%",
                    f"预算 ¥{budget} → ¥{up5}",
                    {"budget_max": up5},
                    f"预算改成 {up5}",
                    tags=["budget", "budget_up_5"],
                )
                seen_budgets.add(up5)
            if up10 > budget and up10 not in seen_budgets:
                add_single(
                    "budget_up_10",
                    "budget",
                    "预算上浮 10%",
                    f"预算 ¥{budget} → ¥{up10}",
                    {"budget_max": up10},
                    f"预算改成 {up10}",
                    tags=["budget", "budget_up_10"],
                )
                seen_budgets.add(up10)
            recent = [
                c for c in candidates if c.observed_at >= now - timedelta(days=7)
            ]
            if recent:
                recent_low = min(c.price for c in recent)
                if recent_low > budget and recent_low not in seen_budgets:
                    add_single(
                        "budget_recent_low",
                        "budget",
                        "预算调到近 7 天最低",
                        f"近 7 天历史最低价 ¥{recent_low}；预算 ¥{budget} → ¥{recent_low}",
                        {"budget_max": recent_low},
                        f"预算改成 {recent_low}",
                        tags=["budget", "recent_low"],
                    )

        # 2) 日期：单日 ±1 / 3 天窗口；窗口扩容；回程 ±1
        d_single = _parse_date(cond.get("date"))
        if d_single is not None:
            for delta, sid, title in (
                (-1, "date_minus_1", "出发日期提前 1 天"),
                (1, "date_plus_1", "出发日期推后 1 天"),
            ):
                new_d = (d_single + timedelta(days=delta)).isoformat()
                add_single(
                    sid,
                    "date",
                    title,
                    f"出发日期 {_md(d_single.isoformat())} → {_md(new_d)}",
                    {"date": new_d},
                    f"改到 {_md(new_d)} 出发",
                    tags=["date", "shift"],
                )
            if cond.get("round_trip") == "1":
                back_d = _parse_date(cond.get("back_date"))
                if back_d is not None:
                    for delta, sid, title in (
                        (-1, "back_date_minus_1", "回程日期提前 1 天"),
                        (1, "back_date_plus_1", "回程日期推后 1 天"),
                    ):
                        new_b = (back_d + timedelta(days=delta)).isoformat()
                        add_single(
                            sid,
                            "date",
                            title,
                            f"回程日期 {_md(back_d.isoformat())} → {_md(new_b)}",
                            {"back_date": new_b},
                            f"回程改到 {_md(new_b)}",
                            tags=["date", "shift", "back"],
                        )
            else:
                start = (d_single - timedelta(days=1)).isoformat()
                end = (d_single + timedelta(days=1)).isoformat()
                add_single(
                    "date_window_3",
                    "date",
                    "接受前后 1 天（3 天窗口）",
                    f"当前 {_md(d_single.isoformat())} → {_md(start)} 至 {_md(end)} 任一天",
                    {"date": None, "date_start": start, "date_end": end},
                    f"改成 {_md(start)} 到 {_md(end)} 之间",
                    tags=["date", "window"],
                )
        elif cond.get("date_start") and cond.get("date_end"):
            start_d = _parse_date(cond.get("date_start"))
            end_d = _parse_date(cond.get("date_end"))
            if start_d is not None and end_d is not None and end_d >= start_d:
                length = (end_d - start_d).days + 1
                if length + 1 <= _MAX_WINDOW_DAYS:
                    new_start = (start_d - timedelta(days=1)).isoformat()
                    add_single(
                        "date_expand_start",
                        "date",
                        "日期窗口提前 1 天",
                        f"{_md(start_d.isoformat())}–{_md(end_d.isoformat())} → {_md(new_start)}–{_md(end_d.isoformat())}",
                        {"date_start": new_start, "date_end": end_d.isoformat()},
                        f"改成 {_md(new_start)} 到 {_md(end_d.isoformat())} 之间",
                        tags=["date", "window"],
                    )
                    new_end = (end_d + timedelta(days=1)).isoformat()
                    add_single(
                        "date_expand_end",
                        "date",
                        "日期窗口推后 1 天",
                        f"{_md(start_d.isoformat())}–{_md(end_d.isoformat())} → {_md(start_d.isoformat())}–{_md(new_end)}",
                        {"date_start": start_d.isoformat(), "date_end": new_end},
                        f"改成 {_md(start_d.isoformat())} 到 {_md(new_end)} 之间",
                        tags=["date", "window"],
                    )
                if length + 2 <= _MAX_WINDOW_DAYS:
                    both_start = (start_d - timedelta(days=1)).isoformat()
                    both_end = (end_d + timedelta(days=1)).isoformat()
                    add_single(
                        "date_expand_both",
                        "date",
                        "日期窗口前后各扩 1 天",
                        f"{_md(start_d.isoformat())}–{_md(end_d.isoformat())} → {_md(both_start)}–{_md(both_end)}",
                        {"date_start": both_start, "date_end": both_end},
                        f"改成 {_md(both_start)} 到 {_md(both_end)} 之间",
                        tags=["date", "window"],
                    )

        # 3) 直飞 → 中转（始终给出该维度模拟；未限制直飞时标记为已满足、不可采纳）
        direct_only = cond.get("direct_only") == "true"
        add_single(
            "allow_transfer",
            "direct",
            "放宽直飞：接受中转",
            "不再只看直飞，把中转航班也纳入候选"
            if direct_only
            else "当前条件已不限制直飞（已接受中转），此项不改变条件",
            {"direct_only": None},
            "中转也行",
            applicable=direct_only,
            tags=["direct", "transfer"],
        )

        # 4) 时段 / 航司 / 航班号 / 舱等放宽
        if cond.get("time_pref"):
            add_single(
                "clear_time_pref",
                "time",
                "放宽时段偏好",
                f"当前偏好{_TIME_LABELS.get(cond['time_pref'], cond['time_pref'])}，放宽为全天航班均可",
                {"time_pref": None},
                "不限时段",
                tags=["time"],
            )
        if cond.get("airline"):
            add_single(
                "clear_airline",
                "airline",
                "放宽航司限制",
                f"当前只盯 {cond['airline']}，放宽为所有航司均可",
                {"airline": None},
                "不限航司",
                tags=["airline"],
            )
        if cond.get("flight_no"):
            add_single(
                "clear_flight_no",
                "flight_no",
                "放宽指定航班",
                f"当前只盯 {cond['flight_no']}，放宽为同航线所有航班",
                {"flight_no": None},
                "不限航班",
                tags=["flight_no"],
            )
        if cond.get("cabin"):
            add_single(
                "clear_cabin",
                "cabin",
                "放宽舱等限制",
                f"当前只坐{_CABIN_CN.get(cond['cabin'], cond['cabin'])}，放宽为所有舱等均可",
                {"cabin": None},
                "不限舱等",
                tags=["cabin"],
            )

        # ---- 组合模拟：预算 + 中转、预算 + 日期、全量放宽 ----
        applicable_singles = [s for s in singles if s["applicable"] and s["patch"]]

        def best_of(predicate) -> dict | None:
            pool = [s for s in applicable_singles if predicate(s)]
            if not pool:
                return None
            return max(pool, key=lambda s: (s["hits"], -s["_priority"], -len(str(s["id"]))))

        budget_best = best_of(lambda s: s["dimension"] == "budget")
        date_best = best_of(lambda s: s["dimension"] == "date")
        transfer_best = best_of(lambda s: s["id"] == "allow_transfer")
        extra_parts = [
            s for s in applicable_singles if s["dimension"] in ("time", "airline", "flight_no", "cabin")
        ]
        combo_specs: list[tuple[str, list[dict]]] = []
        if budget_best and transfer_best:
            combo_specs.append(("combo_budget_transfer", [budget_best, transfer_best]))
        if budget_best and date_best:
            combo_specs.append(("combo_budget_date", [budget_best, date_best]))
        if date_best and transfer_best and not budget_best:
            combo_specs.append(("combo_date_transfer", [date_best, transfer_best]))
        relax_parts = [p for p in [budget_best, date_best, transfer_best, *extra_parts] if p]
        if len(relax_parts) >= 2:
            combo_specs.append(("combo_relax_all", relax_parts))

        combos: list[dict] = []
        seen_combo_patches: set[str] = set()
        combo_priority = 0
        for combo_id, parts in combo_specs:
            merged: dict = {}
            for part in parts:
                for key, value in part["patch"].items():
                    if key in merged and merged[key] != value:
                        continue
                    merged[key] = value
            signature = repr(sorted((str(k), repr(v)) for k, v in merged.items()))
            if signature in seen_combo_patches or not merged:
                continue
            seen_combo_patches.add(signature)
            combo_priority += 1
            apply_text = "，".join(
                dict.fromkeys(part["apply_text"] for part in parts if part.get("apply_text"))
            )
            sim = _simulate(_apply_patch(base, merged), candidates)
            combos.append(
                {
                    "id": combo_id,
                    "dimension": "combo",
                    "title": "组合放宽：" + " + ".join(part["title"] for part in parts),
                    "description": "同时放宽：" + "、".join(part["title"] for part in parts),
                    "patch": merged,
                    "apply_text": apply_text,
                    "applicable": True,
                    "is_combo": True,
                    "parts": [part["id"] for part in parts],
                    "tags": ["combo"],
                    "hits": sim["hits"],
                    "hit_count": sim["hits"],
                    "delta_hits": sim["hits"] - baseline_hits,
                    "latest_hit": sim["latest_hit"],
                    "min_price": sim["min_price"],
                    "is_estimate": True,
                    "_priority": combo_priority,
                }
            )

        singles.sort(
            key=lambda s: (
                0 if s["applicable"] else 1,
                -s["delta_hits"],
                -s["hits"],
                s["_priority"],
            )
        )
        combos.sort(key=lambda s: (-s["hits"], -s["delta_hits"], s["_priority"]))

        what_if = [{**s} for s in singles] + [{**c} for c in combos]
        recommendations = sorted(
            (s for s in what_if if s["applicable"] and s["delta_hits"] > 0),
            key=lambda s: (-s["delta_hits"], -s["hits"], s["_priority"]),
        )[:5]
        for suggestion in what_if:
            suggestion.pop("_priority", None)
        for suggestion in recommendations:
            suggestion.pop("_priority", None)

        # ---- 文案总结 ----
        if not candidates:
            summary = (
                f"近 {days} 天暂无该航线的本地历史报价；先继续蹲守，"
                "以下建议为规则估算，不代表未来价格。"
            )
        else:
            summary = (
                f"近 {days} 天共 {len(candidates)} 条历史候选，按当前条件预计可命中 "
                f"{baseline_hits} 次。"
            )
            if primary:
                summary += "主要卡在：" + "、".join(
                    f"{item['label']}（{item['count']} 次）" for item in primary[:3]
                ) + "。"
            best = next((s for s in recommendations if not s["is_combo"]), None) or (
                recommendations[0] if recommendations else None
            )
            if best is not None:
                latest_hit = best.get("latest_hit")
                detail = (
                    f"（最近命中 ¥{latest_hit['price']} · {_md(latest_hit['date'])}）"
                    if latest_hit
                    else ""
                )
                summary += (
                    f"最有效的单变量放宽是「{best['title']}」，历史预计可命中 {best['hits']} 次{detail}。"
                )
            else:
                summary += "当前条件下暂未看到明显更优的放宽，可继续等待更多巡检样本。"

        coverage = (baseline_hits / len(candidates)) if candidates else 0.0
        trip_days = _days_to_departure(cond, utc_to_local(now).date())
        latest_observed = max((c.observed_at for c in candidates), default=None)
        return {
            "format": "wingwatch-wait-insight-v1",
            "order_id": order.id,
            "order_target": order.target,
            "trigger": trigger,
            "generated_at": now.isoformat(),
            "generated_at_local": utc_to_local(now).strftime("%m-%d %H:%M"),
            "is_estimate": True,
            "disclaimer": DISCLAIMER,
            "history": {
                "days": days,
                "since": since_iso(now, days),
                "candidate_count": len(candidates),
                "routes": routes,
                "sources": {
                    "offer_snapshot": sum(1 for c in candidates if c.source == "offer_snapshot"),
                    "price_snapshot": sum(1 for c in candidates if c.source == "price_snapshot"),
                    "event": sum(1 for c in candidates if c.source == "event"),
                },
                "latest_observed_at": latest_observed.isoformat() if latest_observed else None,
            },
            "waiting": {
                "age_hours": round(max(0.0, (now - order.created_at).total_seconds() / 3600.0), 1),
                "no_hit_hours_threshold": self._no_hit_hours,
                "days_to_departure": trip_days,
                "pre_departure_days_threshold": self._pre_departure_days,
            },
            "current": {
                "hits": baseline_hits,
                "hit_rate": round(coverage, 4),
                "latest_hit": baseline["latest_hit"],
                "min_price": baseline["min_price"],
                "budget_max": base.budget_max,
                "conditions": base.conditions,
            },
            "attribution": attribution,
            "what_if": what_if,
            "combos": [
                {k: v for k, v in c.items() if k != "_priority"} for c in combos
            ],
            "recommendations": recommendations,
            "summary": summary,
            "report_id": None,
        }

    # ---- 自动触发（24h 无命中 / 起飞前 1–2 天仍未蹲到） ----

    def tick(self) -> dict:
        stats = {"triggered": 0, "no_hit_24h": 0, "pre_departure": 0}
        if not self._enabled:
            return stats
        now = self._now_fn()
        today_local = utc_to_local(now).date()
        tasks: list[tuple[int, str]] = []
        with self._session_factory() as session:
            watching = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status == OrderStatus.WATCHING,
                    DelegationOrder.category == OrderCategory.FLIGHT,
                )
            ).all()
            for order in watching:
                triggers: list[str] = []
                if self._is_no_hit_24h(session, order, now):
                    triggers.append("no_hit_24h")
                if self._is_pre_departure(order, today_local):
                    triggers.append("pre_departure")
                for trigger in triggers:
                    exists = session.scalars(
                        select(InsightReport.id)
                        .where(
                            InsightReport.order_id == order.id,
                            InsightReport.trigger == trigger,
                        )
                        .limit(1)
                    ).first()
                    if exists is None:
                        tasks.append((order.id, trigger))

        for order_id, trigger in tasks:
            try:
                report = self.build_report(order_id, trigger=trigger, persist=True)
                with self._session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is not None:
                        session.expunge(order)
                if order is not None and self._notifier is not None:
                    self._notifier.push_insight(order, report)
                stats["triggered"] += 1
                stats[trigger] += 1
            except Exception:  # noqa: BLE001  # 洞察失败不影响清扫/主链路
                logger.exception("等待洞察自动触发失败（忽略）: order=%s trigger=%s", order_id, trigger)
        return stats

    def _is_no_hit_24h(self, session: Session, order: DelegationOrder, now: datetime) -> bool:
        cutoff = now - timedelta(hours=self._no_hit_hours)
        if order.created_at is not None and order.created_at > cutoff:
            return False
        recent_match = session.scalars(
            select(Receipt.id)
            .where(
                Receipt.order_id == order.id,
                Receipt.action == ReceiptAction.MATCHED,
                Receipt.created_at >= cutoff,
            )
            .limit(1)
        ).first()
        return recent_match is None

    def _is_pre_departure(self, order: DelegationOrder, today_local: date_cls) -> bool:
        days = _days_to_departure(order.conditions or {}, today_local)
        return days is not None and 0 <= days <= self._pre_departure_days


# ---------- 辅助函数 ----------


def since_iso(now: datetime, days: int) -> str:
    return (now - timedelta(days=days)).isoformat()


def _days_to_departure(cond: dict, today_local: date_cls) -> int | None:
    dates: list[date_cls] = []
    for key in ("date", "date_start", "back_date"):
        parsed = _parse_date(cond.get(key))
        if parsed is not None:
            dates.append(parsed)
    if not dates:
        return None
    return (min(dates) - today_local).days
