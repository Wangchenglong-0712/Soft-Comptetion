"""公开数据源情报路由（免 Key / 复用已有 Key，可降级，带来源标识）。

覆盖：机场目录/时区、Open-Meteo 天气与空气质量、NOAA 机场 METAR/TAF、
OpenSky 匿名航班状态、高德路径规划/POI/地理编码、汇率、节假日、GOV.UK 旅行建议，
以及按本人委托聚合的出行情报。所有接口只读，不修改委托/不代付。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy import select

from app.api.deps import (
    AuthContext,
    enforce_rate_limit,
    get_auth,
    get_runtime,
    load_owned_order,
)
from app.models import FlightOfferSnapshot
from app.runtime import Runtime
from app.services.flight_fees import PRICE_BASIS_FINAL, PRICE_BASIS_TICKET

router = APIRouter(prefix="/intel", tags=["intel"])


def _ensure_enabled(rt: Runtime) -> None:
    if not rt.intel.enabled:
        raise HTTPException(status_code=503, detail="公开数据源情报已关闭（PUBLIC_DATA_ENABLED=false）")


def _limit(request: Request, rt: Runtime) -> None:
    enforce_rate_limit(
        request,
        rt,
        "public_data",
        limit=rt.settings.public_data_rate_limit_per_minute,
    )


@router.get("/status")
def intel_status(request: Request, rt: Runtime = Depends(get_runtime)) -> dict:
    _limit(request, rt)
    return rt.intel.status()


@router.get("/airports/search")
def search_airports(
    request: Request,
    q: str = Query(min_length=1, max_length=80),
    limit: int = Query(default=10, ge=1, le=50),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    return {"results": rt.intel.airports_search(q, limit=limit)}


@router.get("/airports/{code}")
def airport_detail(
    code: str, request: Request, rt: Runtime = Depends(get_runtime)
) -> dict:
    _limit(request, rt)
    info = rt.intel.airport_info(code[:16])
    if info is None:
        raise HTTPException(status_code=404, detail=f"未找到机场/城市: {code}")
    return info


@router.get("/weather")
def city_weather(
    request: Request,
    city: str = Query(min_length=1, max_length=80),
    date: str = Query(pattern=r"^\d{4}-\d{2}-\d{2}$"),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.weather_for_city(city, date)
    return {"weather": item, "available": item is not None}


@router.get("/airport-weather")
def airport_weather(
    request: Request,
    station: str = Query(min_length=2, max_length=80),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.airport_weather(station)
    return {"airport_weather": item, "available": item is not None}


@router.get("/metar")
def airport_metar(
    request: Request,
    station: str = Query(min_length=2, max_length=80),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.metar(station)
    return {"metar": item, "available": item is not None}


@router.get("/taf")
def airport_taf(
    request: Request,
    station: str = Query(min_length=2, max_length=80),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.taf(station)
    return {"taf": item, "available": item is not None}


@router.get("/flight-status")
def flight_status(
    request: Request,
    airport: str = Query(min_length=2, max_length=80),
    callsign: str | None = Query(default=None, max_length=16),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.flight_status(airport, callsign)
    return {"flight_status": item, "available": item is not None}


@router.get("/route")
def ground_route(
    request: Request,
    origin: str = Query(min_length=1, max_length=80),
    destination: str = Query(min_length=1, max_length=80),
    mode: str = Query(default="driving", pattern="^(driving|walking)$"),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.ground_route(origin, destination, mode=mode)
    return {"route": item, "available": item is not None}


@router.get("/poi")
def poi_search(
    request: Request,
    q: str = Query(min_length=1, max_length=80),
    city: str | None = Query(default=None, max_length=40),
    limit: int = Query(default=5, ge=1, le=10),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    return {"results": rt.intel.poi_search(q, city=city, limit=limit)}


@router.get("/geocode")
def geocode(
    request: Request,
    address: str = Query(min_length=1, max_length=120),
    city: str | None = Query(default=None, max_length=40),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.geocode(address, city=city)
    return {"geocode": item, "available": item is not None}


@router.get("/fx")
def fx_rate(
    request: Request,
    base: str = Query(default="USD", pattern="^[A-Za-z]{3}$"),
    quote: str = Query(default="CNY", pattern="^[A-Za-z]{3}$"),
    amount: float | None = Query(default=None, ge=0.0, le=1_000_000_000.0),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = (
        rt.intel.fx_convert(amount, base, quote)
        if amount is not None
        else rt.intel.fx_latest(base, quote)
    )
    return {"fx": item, "available": item is not None}


@router.get("/holidays")
def holidays(
    request: Request,
    country: str = Query(default="CN", pattern="^[A-Za-z]{2}$"),
    year: int | None = Query(default=None, ge=1900, le=2100),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    rows = rt.intel.holidays(country, year)
    return {"holidays": rows or [], "available": rows is not None}


@router.get("/travel-advice")
def travel_advice(
    request: Request,
    country: str = Query(min_length=2, max_length=64, pattern="^[a-z0-9-]+$"),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    _limit(request, rt)
    _ensure_enabled(rt)
    item = rt.intel.travel_advice(country)
    return {"advice": item, "available": item is not None}


@router.get("/orders/{order_id}")
def order_travel_intel(
    order_id: int,
    request: Request,
    auth: AuthContext = Depends(get_auth),
    rt: Runtime = Depends(get_runtime),
) -> dict:
    """按委托聚合实时外部情报（机场/天气/机场气象/接驳/节假日/汇率/航班动态）。"""
    _limit(request, rt)
    _ensure_enabled(rt)
    order = load_owned_order(rt, order_id, auth)
    cond = dict(order.conditions or {})
    route = cond.get("route") or cond.get("back_route") or order.target
    date_str = cond.get("date") or cond.get("date_start")
    back_date = cond.get("back_date")
    flight_no = cond.get("flight_no") or ""
    if not flight_no and route and date_str:
        basis = (
            PRICE_BASIS_FINAL
            if rt.settings.flight_fare_include_fees
            else PRICE_BASIS_TICKET
        )
        with rt.session_factory() as session:
            offer = session.scalars(
                select(FlightOfferSnapshot)
                .where(
                    FlightOfferSnapshot.route == str(route),
                    FlightOfferSnapshot.date == str(date_str),
                    FlightOfferSnapshot.price_basis == basis,
                )
                .order_by(FlightOfferSnapshot.observed_at.desc(), FlightOfferSnapshot.id.desc())
                .limit(1)
            ).first()
            if offer is not None and offer.flight_no:
                flight_no = offer.flight_no
    intel = rt.intel.trip_context(
        str(route),
        str(date_str) if date_str else None,
        flight_no=flight_no or None,
        back_date=str(back_date) if back_date else None,
    )
    return {"order_id": order.id, "intel": intel, "available": intel is not None}


__all__ = ["router"]
