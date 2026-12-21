"""价格趋势：按委托单的航线/日期窗口汇总近 N 天巡检快照（用户端画小折线、看历史最低）。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import DelegationOrder, FlightPriceSnapshot
from app.services.clock import now_utc, utc_to_local
from app.services.flight_fees import PRICE_BASIS_FINAL
from app.services.real_flight import RealFlightPoller


def _order_dates(cond: dict) -> set[str]:
    """委托单关心的出发日期集合：单日 / 日期窗口 / 往返去回两程。"""
    dates = set(RealFlightPoller._window_dates(cond))
    if cond.get("date"):
        dates.add(str(cond["date"]))
    if cond.get("round_trip") == "1" and cond.get("back_date"):
        dates.add(str(cond["back_date"]))
    return dates


def build_price_trend(
    session: Session,
    order: DelegationOrder,
    *,
    days: int = 7,
    price_basis: str = PRICE_BASIS_FINAL,
) -> dict:
    """返回近 days 天该委托单航线（及其日期集合）的价格快照序列，按时间升序。

    只统计同一价格口径（默认 final=含税估算价）的快照，避免升级前后票面价/含税价混画折线。
    """
    cond = order.conditions or {}
    route = cond.get("route")
    empty = {"route": route, "days": days, "low": None, "latest": None, "points": []}
    if not route:
        return empty

    cutoff = now_utc() - timedelta(days=days)
    stmt = (
        select(FlightPriceSnapshot)
        .where(
            FlightPriceSnapshot.route == route,
            FlightPriceSnapshot.checked_at >= cutoff,
            FlightPriceSnapshot.price_basis == price_basis,
        )
        .order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
    )
    wanted_dates = _order_dates(cond)
    if wanted_dates:
        stmt = stmt.where(FlightPriceSnapshot.date.in_(sorted(wanted_dates)))

    rows = session.scalars(stmt).all()
    if not rows:
        return empty
    points = [
        {
            "date": row.date,
            "min_price": row.min_price,
            "flight_no": row.flight_no,
            "checked_at_local": utc_to_local(row.checked_at).strftime("%m-%d %H:%M"),
        }
        for row in rows
    ]
    return {
        "route": route,
        "days": days,
        "low": min(row.min_price for row in rows),
        "latest": points[-1]["min_price"],
        "points": points,
    }
