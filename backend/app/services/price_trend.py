"""价格趋势：按委托单的航线/日期窗口汇总近 N 天行情（用户端画小折线、看历史最低）。

口径：
- 有真实报价明细（``flight_offer_snapshots``）时，按委托偏好（直飞/舱等/航司/时段/航班号）
  过滤后再取每个巡检时刻的最低价；灵活日期窗口把同一时刻的多日期报价合并成一个最低点；
- 往返单同时纳入回程航线（back_route）与回程日期；
- 旧库/测试数据完全没有报价明细时，回退到 ``flight_price_snapshots``（同航线/日期集合）。
"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.enums import OrderCategory
from app.models import DelegationOrder, FlightPriceSnapshot
from app.services.clock import now_utc, utc_to_local
from app.services.flight_fees import PRICE_BASIS_FINAL
from app.services.price_history import load_preferred_offers
from app.services.real_flight import RealFlightPoller
from app.services.trip_legs import is_round_trip


def _order_dates(cond: dict) -> set[str]:
    """委托单关心的出发日期集合：单日 / 日期窗口 / 往返去回两程。"""
    dates = set(RealFlightPoller._window_dates(cond))
    if cond.get("date"):
        dates.add(str(cond["date"]))
    if cond.get("round_trip") == "1" and cond.get("back_date"):
        dates.add(str(cond["back_date"]))
    return dates


def _main_dates(cond: dict) -> set[str]:
    dates = set(RealFlightPoller._window_dates(cond))
    if cond.get("date"):
        dates.add(str(cond["date"]))
    return dates


def _empty(route, days) -> dict:
    return {"route": route, "days": days, "low": None, "latest": None, "points": []}


def _build_from_offers(session, order, *, days: int, price_basis: str) -> list[dict] | None:
    cond = order.conditions or {}
    route = cond.get("route")
    cutoff = now_utc() - timedelta(days=days)
    sources = [load_preferred_offers(
        session,
        route=route,
        dates=_main_dates(cond),
        since=cutoff,
        conditions=cond,
        price_basis=price_basis,
    )]
    if is_round_trip(order) and cond.get("back_route") and cond.get("back_date"):
        sources.append(
            load_preferred_offers(
                session,
                route=str(cond["back_route"]),
                dates=[str(cond["back_date"])],
                since=cutoff,
                conditions=cond,
                price_basis=price_basis,
            )
        )
    if all(source is None for source in sources):
        return None  # 完全没有明细：调用方回退快照
    matched = []
    for source in sources:
        if source:
            matched.extend(source)
    if not matched:
        return []
    # 同一巡检时刻的多个日期/两程报价合并成一个最低点
    grouped: dict = {}
    for row in matched:
        key = row.observed_at
        current = grouped.get(key)
        if current is None or int(row.price) < int(current.price):
            grouped[key] = row
    points = []
    for observed_at in sorted(grouped):
        row = grouped[observed_at]
        points.append(
            {
                "date": row.date,
                "min_price": int(row.price),
                "flight_no": row.flight_no,
                "route": row.route,
                "checked_at_local": utc_to_local(row.observed_at).strftime("%m-%d %H:%M"),
            }
        )
    return points


def _build_from_snapshots(session, order, cond: dict, *, days: int, price_basis: str) -> list[dict]:
    route = cond.get("route")
    cutoff = now_utc() - timedelta(days=days)
    stmt = select(FlightPriceSnapshot).where(
        FlightPriceSnapshot.route == route,
        FlightPriceSnapshot.checked_at >= cutoff,
        FlightPriceSnapshot.price_basis == price_basis,
    )
    wanted_dates = _main_dates(cond)
    if wanted_dates:
        stmt = stmt.where(FlightPriceSnapshot.date.in_(sorted(wanted_dates)))
    if is_round_trip(order) and cond.get("back_route") and cond.get("back_date"):
        stmt = stmt.where(
            or_(
                FlightPriceSnapshot.route == route,
                FlightPriceSnapshot.route == str(cond["back_route"]),
            )
        )
        # 上面 route==route 与 date 条件限制主航线；回程独立查询后合并排序
        rows = list(
            session.scalars(
                stmt.where(FlightPriceSnapshot.route == route)
                .order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
            ).all()
        )
        back_rows = list(
            session.scalars(
                select(FlightPriceSnapshot)
                .where(
                    FlightPriceSnapshot.route == str(cond["back_route"]),
                    FlightPriceSnapshot.date == str(cond["back_date"]),
                    FlightPriceSnapshot.checked_at >= cutoff,
                    FlightPriceSnapshot.price_basis == price_basis,
                )
                .order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
            ).all()
        )
        rows = sorted(rows + back_rows, key=lambda r: (r.checked_at, r.id))
    else:
        rows = list(
            session.scalars(
                stmt.order_by(FlightPriceSnapshot.checked_at.asc(), FlightPriceSnapshot.id.asc())
            ).all()
        )
    return [
        {
            "date": row.date,
            "min_price": row.min_price,
            "flight_no": row.flight_no,
            "checked_at_local": utc_to_local(row.checked_at).strftime("%m-%d %H:%M"),
        }
        for row in rows
    ]


def build_price_trend(
    session: Session,
    order: DelegationOrder,
    *,
    days: int = 7,
    price_basis: str = PRICE_BASIS_FINAL,
) -> dict:
    """返回近 days 天该委托单的偏好匹配行情序列（时间升序）。"""
    cond = order.conditions or {}
    route = cond.get("route")
    empty = _empty(route, days)
    if order.category is not OrderCategory.FLIGHT or not route:
        return empty

    offer_points = _build_from_offers(session, order, days=days, price_basis=price_basis)
    if offer_points is not None:
        points = offer_points
    else:
        points = _build_from_snapshots(session, order, cond, days=days, price_basis=price_basis)
    if not points:
        return empty
    return {
        "route": route,
        "days": days,
        "low": min(p["min_price"] for p in points),
        "latest": points[-1]["min_price"],
        "points": points,
    }
