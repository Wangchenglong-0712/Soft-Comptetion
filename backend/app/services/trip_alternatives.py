"""往返/日期组合优化（P-03）：基于本地历史报价快照输出 Pareto 备选与邻近日期价差。

约束：
- 只读历史/本地估算，不自动下单、不改单；所有结果明确标注“基于历史估算，不构成保证”；
- 字段缺失（如旧快照无时长）按可得信息展示，不编造；
- 同一 (日期, 航班号) 取最近一次报价；Pareto 以（价格, 时长）同时最小化为目标。
"""

from __future__ import annotations

from datetime import date as date_cls
from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import sessionmaker

from app.enums import OrderCategory
from app.models import DelegationOrder, FlightOfferSnapshot
from app.services.clock import now_utc
from app.services.flight_fees import PRICE_BASIS_FINAL
from app.services.trip_legs import all_trip_dates

DISCLAIMER = "基于历史本地报价估算，不构成价格保证；最终以飞猪官方页面为准"

_SLOT_LABELS = {
    "red_eye": "凌晨/红眼(00–05)",
    "morning": "早班(05–12)",
    "afternoon": "午间(12–16)",
    "evening": "晚班(16–24)",
    "unknown": "时段未知",
}


class AlternativesError(ValueError):
    """委托不支持组合备选（非机票/缺少航线）。"""


def _slot(depart_time: str) -> str:
    try:
        hour = int(str(depart_time or "")[:2])
    except (TypeError, ValueError):
        return "unknown"
    if 0 <= hour < 5:
        return "red_eye"
    if hour < 12:
        return "morning"
    if hour < 16:
        return "afternoon"
    return "evening"


def _parse_date(raw: str) -> date_cls | None:
    try:
        return date_cls.fromisoformat(str(raw)[:10])
    except (TypeError, ValueError):
        return None


def _dominates(a: dict, b: dict) -> bool:
    a_dur = a.get("duration_min") if a.get("duration_min") is not None else float("inf")
    b_dur = b.get("duration_min") if b.get("duration_min") is not None else float("inf")
    return (
        a["price"] <= b["price"]
        and a_dur <= b_dur
        and (a["price"] < b["price"] or a_dur < b_dur)
    )


class TripAlternativesService:
    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        price_basis: str = PRICE_BASIS_FINAL,
        history_days: int = 30,
        max_candidates: int = 8,
        now_fn=None,
    ) -> None:
        self._session_factory = session_factory
        self._price_basis = price_basis
        self._history_days = max(1, min(int(history_days), 180))
        self._max_candidates = max(1, min(int(max_candidates), 30))
        self._now_fn = now_fn or now_utc

    def build(self, order_id: int) -> dict:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            if order is None:
                raise LookupError(f"委托单不存在: #{order_id}")
            if order.category is not OrderCategory.FLIGHT:
                raise AlternativesError("仅机票委托支持往返/日期组合备选")
            cond = dict(order.conditions or {})
            route = str(cond.get("route") or "")
            if not route and isinstance(cond.get("legs"), list) and cond["legs"]:
                route = str((cond["legs"][0] or {}).get("route") or "")
            if "-" not in route:
                raise AlternativesError("委托缺少航线信息，无法生成备选")
            trip_dates = [str(d)[:10] for d in (all_trip_dates(order) or []) if d]
            if not trip_dates:
                raise AlternativesError("委托缺少出发日期，无法生成备选")
            base_dates = set(trip_dates)
            date_window: set[str] = set(trip_dates)
            for raw in trip_dates:
                day = _parse_date(raw)
                if day is None:
                    continue
                for delta in (-2, -1, 0, 1, 2):
                    date_window.add((day + timedelta(days=delta)).isoformat())
            cutoff = self._now_fn() - timedelta(days=self._history_days)
            rows = list(
                session.scalars(
                    select(FlightOfferSnapshot)
                    .where(
                        FlightOfferSnapshot.route == route,
                        FlightOfferSnapshot.date.in_(sorted(date_window)),
                        FlightOfferSnapshot.price_basis == self._price_basis,
                        FlightOfferSnapshot.observed_at >= cutoff,
                        or_(
                            FlightOfferSnapshot.seats.is_(None),
                            FlightOfferSnapshot.seats > 0,
                        ),
                    )
                    .order_by(
                        FlightOfferSnapshot.observed_at.desc(), FlightOfferSnapshot.id.desc()
                    )
                ).all()
            )

        latest: dict[tuple[str, str], dict] = {}
        for row in rows:
            key = (row.date, row.flight_no or f"#{row.id}")
            if key in latest:
                continue
            depart = str(row.depart_time or "")
            latest[key] = {
                "date": row.date,
                "flight_no": row.flight_no,
                "airline": row.airline,
                "journey_type": row.journey_type,
                "depart_time": depart,
                "arr_time": str(getattr(row, "arr_time", "") or ""),
                "duration_min": getattr(row, "duration_min", None),
                "cabin_class": row.cabin_class,
                "seats": row.seats,
                "price": int(row.price),
                "slot": _slot(depart),
                "slot_label": _SLOT_LABELS[_slot(depart)],
                "observed_at": row.observed_at.isoformat(timespec="seconds"),
                "based_on": "history_estimate",
            }
        candidates = sorted(latest.values(), key=lambda item: (item["price"], item["duration_min"] or 10**6))

        pareto = [
            item
            for item in candidates
            if not any(_dominates(other, item) for other in candidates if other is not item)
        ]
        # 按（价格, 时长）给出 Top N 可读备选（含非 Pareto 的邻近日期候选）
        top = candidates[: self._max_candidates]

        by_slot: dict[str, dict] = {}
        for slot in _SLOT_LABELS:
            in_slot = [item for item in candidates if item["slot"] == slot]
            if in_slot:
                best = min(in_slot, key=lambda item: (item["price"], item["duration_min"] or 10**6))
                by_slot[slot] = {"slot": slot, "label": _SLOT_LABELS[slot], **best}

        min_by_date: dict[str, dict] = {}
        for item in candidates:
            current = min_by_date.get(item["date"])
            if current is None or item["price"] < current["price"]:
                min_by_date[item["date"]] = item
        base_prices = [min_by_date[d]["price"] for d in sorted(base_dates) if d in min_by_date]
        base_min = min(base_prices) if base_prices else None
        nearby = []
        for date_key in sorted(min_by_date):
            if date_key in base_dates:
                continue
            item = min_by_date[date_key]
            delta = (item["price"] - base_min) if base_min is not None else None
            nearby.append(
                {
                    "date": date_key,
                    "min_price": item["price"],
                    "flight_no": item["flight_no"],
                    "depart_time": item["depart_time"],
                    "duration_min": item["duration_min"],
                    "delta_vs_base": delta,
                }
            )

        return {
            "order_id": order_id,
            "route": route,
            "base_dates": sorted(base_dates),
            "dates_considered": sorted(date_window),
            "history_days": self._history_days,
            "price_basis": self._price_basis,
            "snapshots_used": len(rows),
            "candidates": top,
            "pareto": pareto[: self._max_candidates],
            "by_time_slot": by_slot,
            "nearby_dates": nearby,
            "based_on": "history_estimate",
            "disclaimer": DISCLAIMER,
        }


__all__ = ["AlternativesError", "DISCLAIMER", "TripAlternativesService"]
