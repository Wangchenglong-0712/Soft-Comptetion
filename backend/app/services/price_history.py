"""价格历史口径：按委托偏好（直飞/舱等/航司/时段/航班号）过滤报价明细。

背景：``flight_price_snapshots`` 只存整条航线当日最低价（不区分舱等/直飞/航司），
用它给「只看直飞商务舱」的委托算历史最低/趋势/预测会拿经济舱或中转价误导用户。
有 ``flight_offer_snapshots``（真实巡检每轮落库的全部报价明细）时优先按偏好过滤；
完全没有明细的旧库/测试数据才回退到快照口径。
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import FlightOfferSnapshot
from app.services.flight_fees import PRICE_BASIS_FINAL

CABIN_CN = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}
TIME_WINDOWS = {"早": (5, 12), "午": (12, 16), "晚": (16, 24), "红眼": (0, 5)}


_AIRLINE_ALIASES = {
    "国航": "中国国际航空",
    "中国国航": "中国国际航空",
    "东航": "中国东方航空",
    "南航": "中国南方航空",
    "海航": "海南航空",
    "川航": "四川航空",
    "厦航": "厦门航空",
    "深航": "深圳航空",
    "山航": "山东航空",
    "吉祥": "吉祥航空",
    "春秋": "春秋航空",
    "成都航": "成都航空",
    "天津航": "天津航空",
    "首都航": "首都航空",
    "西部航": "西部航空",
    "长龙": "长龙航空",
}


def _canonical_airline(text: str) -> str:
    raw = str(text or "").strip()
    for suffix in ("股份有限公司", "有限责任公司", "公司"):
        raw = raw.replace(suffix, "")
    if raw in _AIRLINE_ALIASES:
        return _AIRLINE_ALIASES[raw]
    for alias, canonical in _AIRLINE_ALIASES.items():
        if raw.startswith(alias) or alias in raw:
            return canonical
    return raw.replace("航空", "").strip()


def airline_matches(want: str, got: str) -> bool:
    want = str(want or "").strip()
    got = str(got or "").strip()
    if not want:
        return True
    if not got:
        return False
    a, b = _canonical_airline(want), _canonical_airline(got)
    if not a or not b:
        return False
    return a in b or b in a or want in got or got in want


def _airline_matches(want: str, got: str) -> bool:
    return airline_matches(want, got)


def _flag_matches(preference, actual) -> bool:
    text = str(preference or "").strip().lower()
    if text not in ("true", "false"):
        return True
    if actual is None:
        return False
    return bool(actual) == (text == "true")


def _pref_matches(
    *,
    direct_only: bool,
    cabin: str | None,
    airline: str | None,
    time_pref: str | None,
    flight_nos: set[str] | None,
    journey_type: str,
    cabin_class: str,
    airline_name: str,
    depart_time: str,
    flight_no: str,
    baggage_kg=None,
    refundable=None,
    changeable=None,
    min_baggage_kg=None,
    require_refundable=None,
    require_changeable=None,
) -> bool:
    if min_baggage_kg:
        try:
            need = int(min_baggage_kg)
        except (TypeError, ValueError):
            need = 0
        if need > 0:
            if baggage_kg is None:
                return False
            try:
                if int(baggage_kg) < need:
                    return False
            except (TypeError, ValueError):
                return False
    if not _flag_matches(require_refundable, refundable):
        return False
    if not _flag_matches(require_changeable, changeable):
        return False
    if direct_only and journey_type != "直达":
        return False
    cabin_cn = CABIN_CN.get(str(cabin or ""))
    if cabin_cn and cabin_cn not in str(cabin_class or ""):
        return False
    if airline and not _airline_matches(str(airline), airline_name):
        return False
    pref = time_pref
    if pref:
        lo, hi = TIME_WINDOWS.get(str(pref), (0, 24))
        try:
            hour = int(str(depart_time or "")[:2])
        except ValueError:
            return False
        if not (lo <= hour < hi):
            return False
    if flight_nos and str(flight_no or "").upper() not in flight_nos:
        return False
    return True


def offer_matches_conditions(offer, conditions: dict | None) -> bool:
    """报价明细（ORM 行）是否满足委托偏好。"""
    cond = conditions or {}
    seats = getattr(offer, "seats", None)
    if seats is not None and int(seats) <= 0:
        return False
    wanted_flights = {
        token.strip().upper()
        for token in str(cond.get("flight_no") or "").split(",")
        if token.strip()
    }
    return _pref_matches(
        direct_only=cond.get("direct_only") == "true",
        cabin=cond.get("cabin"),
        airline=cond.get("airline"),
        time_pref=cond.get("time_pref"),
        flight_nos=wanted_flights,
        journey_type=str(getattr(offer, "journey_type", "") or ""),
        cabin_class=str(getattr(offer, "cabin_class", "") or ""),
        airline_name=str(getattr(offer, "airline", "") or ""),
        depart_time=str(getattr(offer, "depart_time", "") or ""),
        flight_no=str(getattr(offer, "flight_no", "") or ""),
        baggage_kg=getattr(offer, "baggage_kg", None),
        refundable=getattr(offer, "refundable", None),
        changeable=getattr(offer, "changeable", None),
        min_baggage_kg=cond.get("min_checked_baggage_kg"),
        require_refundable=cond.get("refundable"),
        require_changeable=cond.get("changeable"),
    )


def offer_matches_leg(offer, leg: dict) -> bool:
    """报价明细是否满足巡检 leg 的偏好（与 RealFlightPoller._eligible 同口径）。"""
    seats = getattr(offer, "seats", None)
    if seats is not None and int(seats) <= 0:
        return False
    return _pref_matches(
        direct_only=bool(leg.get("direct_only")),
        cabin=leg.get("cabin"),
        airline=leg.get("airline"),
        time_pref=leg.get("time_pref"),
        flight_nos=leg.get("flight_nos") or set(),
        journey_type=str(getattr(offer, "journey_type", "") or ""),
        cabin_class=str(getattr(offer, "cabin_class", "") or ""),
        airline_name=str(getattr(offer, "airline", "") or ""),
        depart_time=str(getattr(offer, "depart_time", "") or ""),
        flight_no=str(getattr(offer, "flight_no", "") or ""),
        baggage_kg=getattr(offer, "baggage_kg", None),
        refundable=getattr(offer, "refundable", None),
        changeable=getattr(offer, "changeable", None),
        min_baggage_kg=leg.get("min_checked_baggage_kg"),
        require_refundable=leg.get("refundable"),
        require_changeable=leg.get("changeable"),
    )


def load_preferred_offers(
    session: Session,
    *,
    route: str,
    dates: list[str] | set[str],
    since: datetime,
    conditions: dict | None,
    price_basis: str = PRICE_BASIS_FINAL,
) -> list:
    """加载某航线/日期集合近期的报价明细（按偏好过滤）；无任何明细时返回 None（调用方回退快照）。"""
    date_list = sorted({str(d) for d in dates if d})
    if not route or not date_list:
        return None
    rows = list(
        session.scalars(
            select(FlightOfferSnapshot)
            .where(
                FlightOfferSnapshot.route == route,
                FlightOfferSnapshot.date.in_(date_list),
                FlightOfferSnapshot.observed_at >= since,
                FlightOfferSnapshot.price_basis == price_basis,
            )
            .order_by(FlightOfferSnapshot.observed_at.asc(), FlightOfferSnapshot.id.asc())
        ).all()
    )
    if not rows:
        return None
    return [row for row in rows if offer_matches_conditions(row, conditions)]
