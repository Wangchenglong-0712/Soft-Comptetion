"""统一外接情报服务：把免 Key/复用已有 Key 的公开源聚合为可降级、可署名的结果。

覆盖：
- 机场目录/时区（OurAirports + OpenFlights 本地数据）
- Open-Meteo 天气/空气质量/地理编码
- NOAA 机场 METAR/TAF
- OpenSky 匿名航班状态
- 高德路径规划/POI/地理编码（复用 GAODE_API_KEY）
- Frankfurter/open.er-api 汇率
- Nager.Date 节假日
- GOV.UK FCDO 旅行建议

每个子项都有独立开关与超时；失败仅返回 None/空，不影响主流程。
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

from app.config import Settings
from app.services.airports import AirportDirectory
from app.services.clock import now_utc, utc_to_local
from app.services.flight_fees import city_coordinates, city_info, route_region
from app.services.public_sources import (
    AmapWebClient,
    AviationWeatherClient,
    FxRateClient,
    HolidayClient,
    OpenMeteoClient,
    OpenSkyClient,
    TravelAdviceClient,
)

logger = logging.getLogger(__name__)

DISCLAIMER = "外部公开信息仅作行程辅助，航班动态/天气/交通/节假日请以官方最新发布为准"


def _safe_call(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 - 外部增强失败不阻塞主链路
        logger.warning("外部情报子项失败（已降级忽略）: %s", exc)
        return None


def _split_route(route: str | None) -> tuple[str, str]:
    text = str(route or "").strip()
    for sep in ("-", "—", "－", "→"):
        if sep in text:
            origin, dest = (part.strip() for part in text.split(sep, 1))
            return origin, dest
    return "", ""


def _valid_date(date_str: str | None) -> str | None:
    text = str(date_str or "").strip()[:10]
    if not text:
        return None
    try:
        datetime.fromisoformat(text)
    except ValueError:
        return None
    return text


class TravelIntelService:
    """对外部情报源的统一门面（可注入假客户端用于零网络测试）。"""

    def __init__(
        self,
        settings: Settings,
        *,
        airports: AirportDirectory | None = None,
        open_meteo: OpenMeteoClient | None = None,
        aviation_weather: AviationWeatherClient | None = None,
        opensky: OpenSkyClient | None = None,
        amap_web: AmapWebClient | None = None,
        fx: FxRateClient | None = None,
        holidays: HolidayClient | None = None,
        travel_advice: TravelAdviceClient | None = None,
    ) -> None:
        self._settings = settings
        self.enabled = bool(getattr(settings, "public_data_enabled", True))
        self._airports = airports or AirportDirectory()
        self._open_meteo = open_meteo
        if self._open_meteo is None and self.enabled and settings.open_meteo_enabled:
            self._open_meteo = OpenMeteoClient(settings)
        self._aviation_weather = aviation_weather
        if self._aviation_weather is None and self.enabled and settings.noaa_weather_enabled:
            self._aviation_weather = AviationWeatherClient(settings)
        self._opensky = opensky
        if self._opensky is None and self.enabled and settings.opensky_enabled:
            self._opensky = OpenSkyClient(settings)
        self._amap_web = amap_web
        if self._amap_web is None and self.enabled and settings.amap_web_enabled and settings.gaode_api_key:
            self._amap_web = AmapWebClient(settings)
        self._fx = fx
        if self._fx is None and self.enabled and settings.fx_rates_enabled:
            self._fx = FxRateClient(settings)
        self._holidays = holidays
        if self._holidays is None and self.enabled and settings.holidays_enabled:
            self._holidays = HolidayClient(settings)
        self._travel_advice = travel_advice
        if self._travel_advice is None and self.enabled and settings.travel_advisories_enabled:
            self._travel_advice = TravelAdviceClient(settings)

    @property
    def airports(self) -> AirportDirectory:
        return self._airports

    def status(self) -> dict:
        """数据源开关/配置状态（不发起外网请求，不泄露密钥）。"""
        sources = {
            "open_meteo": {
                "enabled": bool(self.enabled and self._settings.open_meteo_enabled),
                "requires_key": False,
                "label": "Open-Meteo（天气/空气质量/地理编码）",
            },
            "noaa_awc": {
                "enabled": bool(self.enabled and self._settings.noaa_weather_enabled),
                "requires_key": False,
                "label": "NOAA Aviation Weather（METAR/TAF）",
            },
            "opensky": {
                "enabled": bool(self.enabled and self._settings.opensky_enabled),
                "requires_key": False,
                "label": "OpenSky Network（匿名航班状态）",
            },
            "amap_web": {
                "enabled": bool(
                    self.enabled and self._settings.amap_web_enabled and self._settings.gaode_api_key
                ),
                "requires_key": True,
                "key_configured": bool(self._settings.gaode_api_key),
                "label": "高德 Web 服务（复用 GAODE_API_KEY）",
            },
            "fx_rates": {
                "enabled": bool(self.enabled and self._settings.fx_rates_enabled),
                "requires_key": False,
                "label": "Frankfurter / open.er-api（汇率）",
            },
            "holidays": {
                "enabled": bool(self.enabled and self._settings.holidays_enabled),
                "requires_key": False,
                "label": "Nager.Date（公共节假日）",
            },
            "travel_advisories": {
                "enabled": bool(self.enabled and self._settings.travel_advisories_enabled),
                "requires_key": False,
                "label": "GOV.UK FCDO Travel Advice（官方旅行提醒）",
            },
            "airports": {
                "available": True,
                "requires_key": False,
                "label": "OurAirports + OpenFlights（离线机场/时区目录）",
            },
        }
        return {"enabled": self.enabled, "sources": sources, "disclaimer": DISCLAIMER}

    # ---------- 坐标 / 天气 ----------

    def _coords_for(self, city_or_code: str | None) -> tuple[float, float] | None:
        text = str(city_or_code or "").strip()
        if not text:
            return None
        coords = city_coordinates(text)
        if coords is not None:
            return coords
        airport = self._airports.resolve(text)
        if airport:
            return float(airport["lat"]), float(airport["lon"])
        if self._open_meteo is not None and hasattr(self._open_meteo, "geocode"):
            geo = self._open_meteo.geocode(text)
            if geo and geo.get("latitude") is not None and geo.get("longitude") is not None:
                return float(geo["latitude"]), float(geo["longitude"])
        return None

    def weather_for_city(self, city: str, date_str: str) -> dict | None:
        """城市/机场指定日期天气 + 当前空气质量（Open-Meteo）。"""
        if self._open_meteo is None or not self.enabled:
            return None
        date_value = _valid_date(date_str)
        if date_value is None:
            return None
        coords = self._coords_for(city)
        if coords is None:
            return None
        lat, lon = coords
        forecast = self._open_meteo.forecast_for_date(lat, lon, date_value)
        air = self._open_meteo.air_quality(lat, lon)
        if forecast is None and air is None:
            return None
        brief = None
        if forecast:
            weather = forecast.get("weather") or ""
            low = forecast.get("temp_min")
            high = forecast.get("temp_max")
            if weather and low is not None and high is not None:
                brief = f"{weather} {round(low)}~{round(high)}°C"
            elif weather:
                brief = weather
        return {
            "city": city,
            "date": date_value,
            "latitude": round(lat, 4),
            "longitude": round(lon, 4),
            "brief": brief,
            "forecast": forecast,
            "air_quality": air,
            "source": "open_meteo",
            "source_label": "Open-Meteo",
            "fetched_at": utc_to_local(now_utc()).strftime("%Y-%m-%d %H:%M:%S"),
        }

    def weather_brief(self, city: str, date_str: str) -> str | None:
        item = self.weather_for_city(city, date_str)
        return item.get("brief") if item else None

    # ---------- 机场 / 航空气象 / 航班状态 ----------

    def airport(self, code_or_city: str) -> dict | None:
        return self._airports.resolve(code_or_city)

    def airport_info(self, code_or_city: str) -> dict | None:
        airport = self.airport(code_or_city)
        if not airport:
            return None
        return {
            "airport": airport,
            "local_time": self._airports.local_time(airport["iata"] or airport["icao"]),
            "timezone": self._airports.timezone_for(airport["iata"] or airport["icao"]),
        }

    def airports_search(self, query: str, limit: int = 10) -> list[dict]:
        return self._airports.search(query, limit=limit)

    def _resolve_icao(self, station_or_city: str | None) -> str | None:
        text = str(station_or_city or "").strip().upper()
        if not text:
            return None
        airport = self._airports.lookup(text) or self._airports.airport_for_city(station_or_city)
        if airport:
            return airport.get("icao") or airport.get("iata")
        if len(text) in (3, 4) and text.isalnum():
            return text
        return None

    def metar(self, station_or_city: str) -> dict | None:
        if self._aviation_weather is None:
            return None
        icao = self._resolve_icao(station_or_city)
        return self._aviation_weather.metar(icao) if icao else None

    def taf(self, station_or_city: str) -> dict | None:
        if self._aviation_weather is None:
            return None
        icao = self._resolve_icao(station_or_city)
        return self._aviation_weather.taf(icao) if icao else None

    def airport_weather(self, station_or_city: str) -> dict | None:
        airport = self.airport(station_or_city)
        metar = self.metar(station_or_city)
        taf = self.taf(station_or_city)
        if airport is None and metar is None and taf is None:
            return None
        return {
            "airport": airport,
            "local_time": self._airports.local_time(airport["iata"] or airport["icao"])
            if airport
            else None,
            "metar": metar,
            "taf": taf,
        }

    def flight_status(self, city_or_code: str, callsign: str | None = None) -> dict | None:
        if self._opensky is None:
            return None
        airport = self.airport(city_or_code)
        if not airport:
            return None
        states = self._opensky.near_airport(
            float(airport["lat"]),
            float(airport["lon"]),
            radius_deg=1.5,
            callsign=callsign,
            limit=20,
        )
        if states is None:
            return None
        return {
            "airport": {
                "iata": airport.get("iata"),
                "icao": airport.get("icao"),
                "name": airport.get("name"),
                "city": airport.get("city"),
            },
            **states,
        }

    # ---------- 地面交通 / POI / 地理编码 ----------

    def ground_route(
        self,
        origin: str | tuple[float, float],
        destination: str | tuple[float, float],
        *,
        mode: str = "driving",
    ) -> dict | None:
        if self._amap_web is None:
            return None
        if isinstance(origin, tuple):
            o_point = origin
            o_label = ""
        else:
            o_point = self._coords_for(origin)
            o_label = str(origin)
        if isinstance(destination, tuple):
            d_point = destination
            d_label = ""
        else:
            d_point = self._coords_for(destination)
            d_label = str(destination)
        if o_point is None or d_point is None:
            return None
        route = self._amap_web.route(o_point, d_point, mode=mode)
        if route is None:
            return None
        return {
            "origin": o_label or f"{o_point[0]},{o_point[1]}",
            "destination": d_label or f"{d_point[0]},{d_point[1]}",
            "route": route,
        }

    def airport_transfer(
        self, city: str, *, mode: str = "driving", airport_code: str | None = None
    ) -> dict | None:
        """城市中心 ↔ 最近/指定机场地面接驳估算（高德路径规划）。"""
        if self._amap_web is None:
            return None
        city_point = city_coordinates(city)
        airport = self._airports.resolve(airport_code) if airport_code else None
        if airport is None:
            airport = self._airports.airport_for_city(city)
        if airport is None and city_point is not None:
            nearest = self._airports.nearest(city_point[0], city_point[1], limit=1)
            airport = nearest[0] if nearest else None
        if airport is None or city_point is None:
            return None
        route = self._amap_web.route(
            (float(airport["lat"]), float(airport["lon"])), city_point, mode=mode
        )
        if route is None:
            return None
        nearest = self._airports.nearest(city_point[0], city_point[1], limit=1)
        return {
            "city": city,
            "airport": {
                "iata": airport.get("iata"),
                "icao": airport.get("icao"),
                "name": airport.get("name"),
                "distance_to_city_km": nearest[0]["distance_km"] if nearest else None,
            },
            "route": route,
        }

    def poi_search(self, keywords: str, *, city: str | None = None, limit: int = 5) -> list[dict]:
        if self._amap_web is None:
            return []
        return self._amap_web.poi_search(keywords, city=city, limit=limit)

    def geocode(self, address: str, *, city: str | None = None) -> dict | None:
        if self._amap_web is None:
            return None
        return self._amap_web.geocode(address, city=city)

    # ---------- 汇率 / 节假日 / 旅行提醒 ----------

    def fx_latest(self, base: str = "USD", quote: str = "CNY") -> dict | None:
        return self._fx.latest(base, quote) if self._fx is not None else None

    def fx_convert(self, amount: float, base: str = "USD", quote: str = "CNY") -> dict | None:
        return self._fx.convert(amount, base, quote) if self._fx is not None else None

    def holidays(self, country: str = "CN", year: int | None = None) -> list[dict] | None:
        return self._holidays.holidays(country, year) if self._holidays is not None else None

    def holiday_on(self, date_str: str, country: str = "CN") -> dict | None:
        return self._holidays.on_date(date_str, country) if self._holidays is not None else None

    def travel_advice(self, country_slug: str) -> dict | None:
        return self._travel_advice.advice(country_slug) if self._travel_advice is not None else None

    # ---------- 聚合：订单/行程情报 ----------

    def _source_labels(self, *items) -> list[str]:
        labels: list[str] = []

        def walk(value) -> None:
            if isinstance(value, dict):
                label = value.get("source_label")
                if isinstance(label, str) and label and label not in labels:
                    labels.append(label)
                for child in value.values():
                    walk(child)
            elif isinstance(value, (list, tuple)):
                for child in value:
                    walk(child)

        for item in items:
            walk(item)
        return labels

    def trip_context(
        self,
        route: str | None,
        date_str: str | None = None,
        *,
        flight_no: str | None = None,
        back_date: str | None = None,
    ) -> dict | None:
        """聚合一条航线的真实外部情报：天气/空气质量/机场气象/接驳/节假日/汇率/航班状态。"""
        if not self.enabled:
            return None
        route_text = str(route or "").strip()
        origin, destination = _split_route(route_text)
        date_value = _valid_date(date_str)
        back_value = _valid_date(back_date)
        if not destination:
            return None
        dest_airport = self._airports.airport_for_city(destination) or self._airports.resolve(destination)
        origin_airport = self._airports.airport_for_city(origin) or self._airports.resolve(origin)
        region = route_region(route_text)
        dest_info = city_info(destination) or {}
        dest_country = (dest_airport or {}).get("country") or ""
        if region == "domestic":
            dest_country = dest_country or "CN"
        fx_pair = None
        if region != "domestic" and dest_info.get("currency"):
            fx_pair = ("CNY", str(dest_info["currency"]).upper())

        futures: dict[str, object] = {}
        with ThreadPoolExecutor(max_workers=4) as pool:
            if date_value and self._open_meteo is not None:
                futures["weather"] = pool.submit(_safe_call, self.weather_for_city, destination, date_value)
            if dest_airport:
                icao = dest_airport.get("icao")
                if icao and self._aviation_weather is not None:
                    futures["metar"] = pool.submit(_safe_call, self._aviation_weather.metar, icao)
                    futures["taf"] = pool.submit(_safe_call, self._aviation_weather.taf, icao)
                if self._amap_web is not None:
                    futures["transfer"] = pool.submit(_safe_call, self.airport_transfer, destination)
                if flight_no and self._opensky is not None:
                    futures["flight_status"] = pool.submit(
                        _safe_call,
                        self.flight_status,
                        dest_airport.get("iata") or destination,
                        flight_no,
                    )
                if date_value and dest_country and self._holidays is not None:
                    futures["holiday"] = pool.submit(
                        _safe_call, self.holiday_on, date_value, dest_country
                    )
            if back_value and origin and self._open_meteo is not None:
                futures["weather_back"] = pool.submit(
                    _safe_call, self.weather_for_city, origin, back_value
                )
            if fx_pair and self._fx is not None:
                futures["fx"] = pool.submit(_safe_call, self.fx_latest, *fx_pair)

        results: dict[str, object] = {}
        for key, future in futures.items():
            try:
                results[key] = future.result()
            except Exception as exc:  # noqa: BLE001
                logger.warning("外部情报任务 %s 失败（已忽略）: %s", key, exc)
                results[key] = None

        weather = results.get("weather")
        metar = results.get("metar")
        taf = results.get("taf")
        transfer = results.get("transfer")
        holiday = results.get("holiday")
        flight_status = results.get("flight_status")
        weather_back = results.get("weather_back")
        fx = results.get("fx")
        if not any((weather, metar, taf, transfer, holiday, flight_status, weather_back, fx, dest_airport)):
            return None

        origin_block = {
            "city": origin or None,
            "airport": origin_airport,
            "local_time": self._airports.local_time(
                origin_airport.get("iata") or origin_airport.get("icao")
            )
            if origin_airport
            else None,
        }
        destination_block = {
            "city": destination,
            "airport": dest_airport,
            "local_time": self._airports.local_time(
                dest_airport.get("iata") or dest_airport.get("icao")
            )
            if dest_airport
            else None,
            "weather": weather,
            "metar": metar,
            "taf": taf,
        }
        sources = self._source_labels(
            weather, metar, taf, transfer, holiday, flight_status, weather_back, fx
        )
        if dest_airport or origin_airport:
            if "OurAirports + OpenFlights" not in sources:
                sources.append("OurAirports + OpenFlights")
        return {
            "route": route_text,
            "date": date_value,
            "generated_at_local": utc_to_local(now_utc()).strftime("%Y-%m-%d %H:%M"),
            "origin": origin_block,
            "destination": destination_block,
            "ground_transfer": transfer,
            "holiday": holiday,
            "fx": fx,
            "weather_back": weather_back,
            "flight_status": flight_status,
            "sources": sources,
            "disclaimer": DISCLAIMER,
        }


__all__ = ["TravelIntelService", "DISCLAIMER"]
