"""免 Key / 复用已有 Key 的公开数据源客户端。

覆盖：
- Open-Meteo：天气预报 + 空气质量（免 Key；非商业免费，需署名）
- NOAA Aviation Weather Center：机场 METAR/TAF（免 Key）
- OpenSky Network：匿名航班状态/位置（免 Key，匿名限流较严）
- 高德 Web 服务：路径规划 / POI / 地理编码（复用现有 GAODE_API_KEY）
- Frankfurter（ECB）+ open.er-api.com：汇率（免 Key，双源）
- Nager.Date：公共节假日（免 Key）
- GOV.UK Content API：FCDO 海外旅行安全提醒（免 Key）

设计原则：所有外部信息均为增强项——任何超时、限流、解析失败一律返回 None（或空列表）
并记录 warning，绝不阻塞主链路；结果带 TTL 缓存与来源标识。
"""

from __future__ import annotations

import logging
import re
import time
from datetime import date as date_cls
from typing import Any

import httpx

from app.config import Settings
from app.services.clock import now_utc, utc_to_local

logger = logging.getLogger(__name__)

USER_AGENT = "WingWatch/1.0 (+https://github.com/Wangchenglong-0712/Soft-Comptetion)"
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
SLUG_RE = re.compile(r"^[a-z0-9-]{2,64}$")
COUNTRY_RE = re.compile(r"^[A-Za-z]{2}$")
STATION_RE = re.compile(r"^[A-Za-z0-9]{3,4}$")

OPEN_METEO_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
OPEN_METEO_AIR_QUALITY_URL = "https://air-quality-api.open-meteo.com/v1/air-quality"
OPEN_METEO_GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
NOAA_AVIATION_WEATHER_URL = "https://aviationweather.gov/api/data"
OPENSKY_STATES_URL = "https://opensky-network.org/api/states/all"
AMAP_BASE_URL = "https://restapi.amap.com"
FRANKFURTER_URL = "https://api.frankfurter.app/latest"
OPEN_ER_API_URL = "https://open.er-api.com/v6/latest"
NAGER_HOLIDAYS_URL = "https://date.nager.at/api/v3/PublicHolidays"
GOVUK_TRAVEL_ADVICE_URL = "https://www.gov.uk/api/content/foreign-travel-advice"

WMO_WEATHER_CODES: dict[int, str] = {
    0: "晴",
    1: "晴间多云",
    2: "多云",
    3: "阴",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    56: "冻毛毛雨",
    57: "强冻毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    66: "冻雨",
    67: "强冻雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    77: "米雪",
    80: "阵雨",
    81: "强阵雨",
    82: "暴雨",
    85: "阵雪",
    86: "强阵雪",
    95: "雷阵雨",
    96: "雷阵雨伴冰雹",
    99: "强雷阵雨伴冰雹",
}


def _fetched_at() -> str:
    return utc_to_local(now_utc()).strftime("%Y-%m-%d %H:%M:%S")


def _cache_get(cache: dict, key: Any, ttl: float) -> Any:
    entry = cache.get(key)
    if entry is None:
        return None
    ts, value = entry
    if ttl <= 0 or time.monotonic() - ts > ttl:
        return None
    return value


def _cache_set(cache: dict, key: Any, value: Any) -> None:
    cache[key] = (time.monotonic(), value)


def _client_headers() -> dict[str, str]:
    return {"User-Agent": USER_AGENT, "Accept": "application/json"}


def _json_get(
    http: httpx.Client, url: str, params: dict | None, *, label: str
) -> Any | None:
    try:
        resp = http.get(url, params=params)
        if resp.status_code == 204:
            return []
        resp.raise_for_status()
        return resp.json()
    except (httpx.HTTPError, ValueError) as exc:
        logger.warning("%s 查询失败（已降级忽略）: %s", label, exc)
        return None


def _valid_date(text: str | None) -> str | None:
    value = str(text or "").strip()
    if not DATE_RE.match(value):
        return None
    try:
        date_cls.fromisoformat(value)
    except ValueError:
        return None
    return value


def _round_or_none(value: Any, digits: int = 1) -> float | None:
    try:
        return round(float(value), digits)
    except (TypeError, ValueError):
        return None


class OpenMeteoClient:
    """Open-Meteo 天气/空气质量（免 Key，支持全球坐标）。"""

    source = "open_meteo"
    source_label = "Open-Meteo"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.open_meteo_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = (
            float(cache_ttl_seconds)
            if cache_ttl_seconds is not None
            else float(settings.public_data_cache_ttl_seconds)
        )
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def forecast_for_date(
        self, latitude: float, longitude: float, date_str: str
    ) -> dict | None:
        """指定坐标/日期的每日预报；超出预报范围或失败返回 None。"""
        if not self._enabled:
            return None
        date_value = _valid_date(date_str)
        if date_value is None:
            return None
        key = ("forecast", round(float(latitude), 3), round(float(longitude), 3), date_value)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            OPEN_METEO_FORECAST_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "daily": (
                    "weather_code,temperature_2m_max,temperature_2m_min,"
                    "precipitation_probability_max,wind_speed_10m_max"
                ),
                "timezone": "auto",
                "start_date": date_value,
                "end_date": date_value,
            },
            label="Open-Meteo 天气",
        )
        daily = (data or {}).get("daily") or {}
        times = daily.get("time") or []
        if not isinstance(times, list) or date_value not in times:
            return None
        idx = times.index(date_value)
        try:
            code = int((daily.get("weather_code") or [])[idx])
        except (IndexError, TypeError, ValueError):
            code = -1
        temps_max = daily.get("temperature_2m_max") or []
        temps_min = daily.get("temperature_2m_min") or []
        precip = daily.get("precipitation_probability_max") or []
        wind = daily.get("wind_speed_10m_max") or []
        result = {
            "date": date_value,
            "weather_code": code,
            "weather": WMO_WEATHER_CODES.get(code, "天气未知"),
            "temp_max": _round_or_none(temps_max[idx] if idx < len(temps_max) else None),
            "temp_min": _round_or_none(temps_min[idx] if idx < len(temps_min) else None),
            "precipitation_probability": _round_or_none(precip[idx] if idx < len(precip) else None, 0),
            "wind_speed_max": _round_or_none(wind[idx] if idx < len(wind) else None),
            "timezone": (data or {}).get("timezone"),
            "latitude": _round_or_none((data or {}).get("latitude"), 4),
            "longitude": _round_or_none((data or {}).get("longitude"), 4),
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result

    def forecast_brief(self, latitude: float, longitude: float, date_str: str) -> str | None:
        """"多云 11~23°C" 形式摘要，兼容现有天气/提醒解析。"""
        item = self.forecast_for_date(latitude, longitude, date_str)
        if not item:
            return None
        weather = item.get("weather") or ""
        low = item.get("temp_min")
        high = item.get("temp_max")
        if not weather:
            return None
        if low is not None and high is not None:
            return f"{weather} {round(low)}~{round(high)}°C"
        return weather

    def air_quality(self, latitude: float, longitude: float) -> dict | None:
        """当前空气质量（PM2.5 + US AQI 分级）。"""
        if not self._enabled:
            return None
        key = ("air", round(float(latitude), 3), round(float(longitude), 3))
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            OPEN_METEO_AIR_QUALITY_URL,
            {
                "latitude": latitude,
                "longitude": longitude,
                "current": "pm2_5,us_aqi",
                "timezone": "auto",
            },
            label="Open-Meteo 空气质量",
        )
        current = (data or {}).get("current") or {}
        if "pm2_5" not in current and "us_aqi" not in current:
            return None
        aqi = _round_or_none(current.get("us_aqi"), 0)
        result = {
            "pm2_5": _round_or_none(current.get("pm2_5")),
            "us_aqi": aqi,
            "level": _aqi_level(aqi),
            "time": current.get("time"),
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result

    def geocode(self, name: str) -> dict | None:
        """城市/地点名 → 坐标（免 Key；用于不在本地城市表里的目的地）。"""
        if not self._enabled:
            return None
        text = str(name or "").strip()[:80]
        if not text:
            return None
        key = ("geo", text.lower())
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            OPEN_METEO_GEOCODING_URL,
            {"name": text, "count": 1, "language": "zh", "format": "json"},
            label="Open-Meteo 地理编码",
        )
        rows = (data or {}).get("results") or []
        if not rows or not isinstance(rows[0], dict):
            return None
        row = rows[0]
        lat = _round_or_none(row.get("latitude"), 4)
        lon = _round_or_none(row.get("longitude"), 4)
        if lat is None or lon is None:
            return None
        result = {
            "name": row.get("name"),
            "country": row.get("country"),
            "admin1": row.get("admin1"),
            "latitude": lat,
            "longitude": lon,
            "timezone": row.get("timezone"),
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result


def _aqi_level(aqi: float | None) -> str:
    if aqi is None:
        return "未知"
    if aqi <= 50:
        return "优"
    if aqi <= 100:
        return "良"
    if aqi <= 150:
        return "轻度污染"
    if aqi <= 200:
        return "中度污染"
    if aqi <= 300:
        return "重度污染"
    return "严重污染"


class AviationWeatherClient:
    """NOAA Aviation Weather Center：机场 METAR / TAF（免 Key）。"""

    source = "noaa_awc"
    source_label = "NOAA Aviation Weather"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.noaa_weather_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = (
            float(cache_ttl_seconds)
            if cache_ttl_seconds is not None
            else float(settings.public_data_cache_ttl_seconds)
        )
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def metar(self, station: str) -> dict | None:
        """机场 METAR 摘要。station 可为 IATA（自动交由调用方转 ICAO）或 ICAO。"""
        return self._fetch("metar", station)

    def taf(self, station: str) -> dict | None:
        """机场 TAF 预报摘要。"""
        return self._fetch("taf", station)

    def _fetch(self, kind: str, station: str) -> dict | None:
        if not self._enabled:
            return None
        code = str(station or "").strip().upper()
        if not STATION_RE.match(code):
            return None
        key = (kind, code)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            f"{NOAA_AVIATION_WEATHER_URL}/{kind}",
            {"ids": code, "format": "json"},
            label="NOAA 航空气象",
        )
        rows = data if isinstance(data, list) else []
        if not rows or not isinstance(rows[0], dict):
            return None
        row = rows[0]
        raw = row.get("rawOb") if kind == "metar" else row.get("rawTAF")
        if not raw:
            return None
        result: dict[str, Any] = {
            "station": code,
            "type": kind.upper(),
            "raw": str(raw)[:800],
            "report_time": row.get("reportTime") or row.get("issueTime"),
            "name": row.get("name"),
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        if kind == "metar":
            result.update(
                {
                    "temperature_c": row.get("temp"),
                    "dewpoint_c": row.get("dewp"),
                    "wind_speed": row.get("wspd"),
                    "wind_direction": row.get("wdir"),
                    "visibility": row.get("visib"),
                    "flight_category": row.get("fltCat"),
                }
            )
        else:
            result.update(
                {
                    "issue_time": row.get("issueTime"),
                    "valid_from": row.get("validTimeFrom"),
                    "valid_to": row.get("validTimeTo"),
                }
            )
        _cache_set(self._cache, key, result)
        return result


class OpenSkyClient:
    """OpenSky Network 匿名航班状态（免 Key；匿名限流严格，失败静默降级）。"""

    source = "opensky"
    source_label = "OpenSky Network"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float = 30.0,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.opensky_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = float(cache_ttl_seconds)
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def states_in_bbox(
        self,
        lamin: float,
        lomin: float,
        lamax: float,
        lomax: float,
        *,
        callsign: str | None = None,
        limit: int = 20,
    ) -> dict | None:
        """矩形空域内的航班状态（可选按呼号前缀过滤）。"""
        if not self._enabled:
            return None
        coords = [float(lamin), float(lomin), float(lamax), float(lomax)]
        if not (-90 <= coords[0] < coords[2] <= 90 and -180 <= coords[1] < coords[3] <= 180):
            return None
        code = str(callsign or "").strip().upper().replace(" ", "")
        key = ("states", *(round(v, 2) for v in coords), code)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            OPENSKY_STATES_URL,
            {
                "lamin": coords[0],
                "lomin": coords[1],
                "lamax": coords[2],
                "lomax": coords[3],
            },
            label="OpenSky 航班状态",
        )
        if not isinstance(data, dict) or not isinstance(data.get("states"), list):
            return None
        states: list[dict] = []
        for raw in data.get("states") or []:
            if not isinstance(raw, (list, tuple)) or len(raw) < 11:
                continue
            raw_callsign = str(raw[1] or "").strip().upper()
            if code and not (raw_callsign.startswith(code) or code in raw_callsign):
                continue
            states.append(
                {
                    "icao24": str(raw[0] or ""),
                    "callsign": raw_callsign,
                    "origin_country": raw[2],
                    "longitude": raw[5],
                    "latitude": raw[6],
                    "baro_altitude_m": raw[7],
                    "on_ground": bool(raw[8]),
                    "velocity_mps": raw[9],
                    "heading": raw[10],
                    "squawk": raw[14] if len(raw) > 14 else None,
                }
            )
            if len(states) >= max(1, min(int(limit or 20), 50)):
                break
        result = {
            "count": len(states),
            "states": states,
            "query_time": data.get("time"),
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result

    def near_airport(
        self,
        latitude: float,
        longitude: float,
        *,
        radius_deg: float = 1.5,
        callsign: str | None = None,
        limit: int = 20,
    ) -> dict | None:
        radius = max(0.2, min(float(radius_deg), 10.0))
        return self.states_in_bbox(
            max(-90.0, float(latitude) - radius),
            max(-180.0, float(longitude) - radius),
            min(90.0, float(latitude) + radius),
            min(180.0, float(longitude) + radius),
            callsign=callsign,
            limit=limit,
        )


class AmapWebClient:
    """高德 Web 服务扩展（复用已有 GAODE_API_KEY）：路径规划 / POI / 地理编码。"""

    source = "amap"
    source_label = "高德地图"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._key = settings.gaode_api_key
        self._enabled = bool(
            settings.public_data_enabled and settings.amap_web_enabled and self._key
        )
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = (
            float(cache_ttl_seconds)
            if cache_ttl_seconds is not None
            else float(settings.public_data_cache_ttl_seconds)
        )
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def _get(self, path: str, params: dict, *, label: str) -> dict | None:
        if not self._enabled:
            return None
        query = {**params, "key": self._key}
        try:
            resp = self._http.get(f"{AMAP_BASE_URL}{path}", params=query)
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("%s 查询失败（已降级忽略）: %s", label, exc)
            return None
        if not isinstance(data, dict) or str(data.get("status")) != "1":
            logger.warning("%s 返回异常状态: %r", label, (data or {}).get("info") if isinstance(data, dict) else data)
            return None
        return data

    def route(
        self,
        origin: tuple[float, float],
        destination: tuple[float, float],
        *,
        mode: str = "driving",
    ) -> dict | None:
        """路径规划；origin/destination 为 (纬度, 经度)。mode: driving / walking。"""
        if not self._enabled:
            return None
        mode_key = str(mode or "driving").strip().lower()
        if mode_key not in {"driving", "walking"}:
            return None
        try:
            olat, olon = float(origin[0]), float(origin[1])
            dlat, dlon = float(destination[0]), float(destination[1])
        except (TypeError, ValueError, IndexError):
            return None
        key = ("route", mode_key, round(olat, 4), round(olon, 4), round(dlat, 4), round(dlon, 4))
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = self._get(
            f"/v3/direction/{mode_key}",
            {
                "origin": f"{olon:.6f},{olat:.6f}",
                "destination": f"{dlon:.6f},{dlat:.6f}",
            },
            label="高德路径规划",
        )
        paths = ((data or {}).get("route") or {}).get("paths") or []
        first = paths[0] if paths and isinstance(paths[0], dict) else None
        if not first:
            return None
        try:
            distance_m = int(float(first.get("distance")))
            duration_s = int(float(first.get("duration") or 0))
        except (TypeError, ValueError):
            return None
        result = {
            "mode": mode_key,
            "distance_m": distance_m,
            "distance_km": round(distance_m / 1000.0, 1),
            "duration_s": duration_s,
            "duration_minutes": max(1, round(duration_s / 60.0)) if duration_s else None,
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result

    def poi_search(
        self, keywords: str, *, city: str | None = None, limit: int = 5
    ) -> list[dict]:
        """POI 文本搜索（最多 1–10 条），失败返回空列表。"""
        if not self._enabled:
            return []
        text = str(keywords or "").strip()[:80]
        if not text:
            return []
        limit = max(1, min(int(limit or 5), 10))
        city_text = str(city or "").strip()[:40]
        key = ("poi", text, city_text, limit)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        params: dict[str, Any] = {"keywords": text, "offset": limit, "page": 1, "extensions": "base"}
        if city_text:
            params["city"] = city_text
        data = self._get("/v3/place/text", params, label="高德 POI 搜索")
        results: list[dict] = []
        for row in (data or {}).get("pois") or []:
            if not isinstance(row, dict):
                continue
            location = str(row.get("location") or "")
            lon = lat = None
            if "," in location:
                try:
                    lon_s, lat_s = location.split(",", 1)
                    lon, lat = round(float(lon_s), 6), round(float(lat_s), 6)
                except ValueError:
                    lon = lat = None
            results.append(
                {
                    "name": str(row.get("name") or "")[:120],
                    "address": str(row.get("address") or "")[:160],
                    "type": str(row.get("type") or "")[:80],
                    "city": row.get("cityname"),
                    "latitude": lat,
                    "longitude": lon,
                }
            )
            if len(results) >= limit:
                break
        _cache_set(self._cache, key, results)
        return results

    def geocode(self, address: str, *, city: str | None = None) -> dict | None:
        """地址 → 坐标（纬度/经度）。"""
        if not self._enabled:
            return None
        text = str(address or "").strip()[:120]
        if not text:
            return None
        city_text = str(city or "").strip()[:40]
        key = ("geo", text, city_text)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        params: dict[str, Any] = {"address": text}
        if city_text:
            params["city"] = city_text
        data = self._get("/v3/geocode/geo", params, label="高德地理编码")
        rows = (data or {}).get("geocodes") or []
        if not rows or not isinstance(rows[0], dict):
            return None
        location = str(rows[0].get("location") or "")
        if "," not in location:
            return None
        try:
            lon_s, lat_s = location.split(",", 1)
            lat, lon = round(float(lat_s), 6), round(float(lon_s), 6)
        except ValueError:
            return None
        result = {
            "address": text,
            "formatted_address": rows[0].get("formatted_address"),
            "city": rows[0].get("city"),
            "adcode": rows[0].get("adcode"),
            "latitude": lat,
            "longitude": lon,
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, key, result)
        return result


class FxRateClient:
    """汇率客户端：Frankfurter（ECB）主源 + open.er-api.com 备用源，均免 Key。"""

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.fx_rates_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = (
            float(cache_ttl_seconds)
            if cache_ttl_seconds is not None
            else max(3600.0, float(settings.public_data_cache_ttl_seconds))
        )
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def latest(self, base: str = "USD", quote: str = "CNY") -> dict | None:
        if not self._enabled:
            return None
        base_code = str(base or "").strip().upper()
        quote_code = str(quote or "").strip().upper()
        if not re.match(r"^[A-Z]{3}$", base_code) or not re.match(r"^[A-Z]{3}$", quote_code):
            return None
        if base_code == quote_code:
            return {
                "base": base_code,
                "quote": quote_code,
                "rate": 1.0,
                "date": utc_to_local(now_utc()).strftime("%Y-%m-%d"),
                "source": "identity",
                "source_label": "同币种",
                "fetched_at": _fetched_at(),
            }
        key = (base_code, quote_code)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        result = self._frankfurter(base_code, quote_code) or self._open_er(base_code, quote_code)
        if result is not None:
            _cache_set(self._cache, key, result)
        return result

    def _frankfurter(self, base: str, quote: str) -> dict | None:
        try:
            resp = self._http.get(FRANKFURTER_URL, params={"from": base, "to": quote})
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError):
            return None
        rates = data.get("rates") if isinstance(data, dict) else None
        try:
            rate = float((rates or {})[quote])
        except (KeyError, TypeError, ValueError):
            return None
        return {
            "base": base,
            "quote": quote,
            "rate": rate,
            "date": data.get("date"),
            "source": "frankfurter",
            "source_label": "Frankfurter（ECB）",
            "fetched_at": _fetched_at(),
        }

    def _open_er(self, base: str, quote: str) -> dict | None:
        try:
            resp = self._http.get(f"{OPEN_ER_API_URL}/{base}")
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("汇率查询失败（Frankfurter 与 open.er-api 均不可用）: %s", exc)
            return None
        if not isinstance(data, dict) or data.get("result") != "success":
            return None
        try:
            rate = float((data.get("rates") or {})[quote])
        except (KeyError, TypeError, ValueError):
            return None
        return {
            "base": base,
            "quote": quote,
            "rate": rate,
            "date": data.get("time_last_update_utc"),
            "source": "open_er_api",
            "source_label": "open.er-api.com",
            "fetched_at": _fetched_at(),
        }

    def convert(self, amount: float, base: str = "USD", quote: str = "CNY") -> dict | None:
        item = self.latest(base, quote)
        if item is None:
            return None
        try:
            value = round(float(amount) * float(item["rate"]), 2)
        except (TypeError, ValueError):
            return None
        return {**item, "amount": float(amount), "converted": value}


class HolidayClient:
    """公共节假日（Nager.Date，免 Key；含中国公共假期，调休以官方公告为准）。"""

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float = 86400.0,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.holidays_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = float(cache_ttl_seconds)
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def holidays(self, country: str = "CN", year: int | None = None) -> list[dict] | None:
        if not self._enabled:
            return None
        code = str(country or "").strip().upper()
        if not COUNTRY_RE.match(code):
            return None
        try:
            year_value = int(year if year is not None else utc_to_local(now_utc()).year)
        except (TypeError, ValueError):
            return None
        if not 1900 <= year_value <= 2100:
            return None
        key = (code, year_value)
        cached = _cache_get(self._cache, key, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            f"{NAGER_HOLIDAYS_URL}/{year_value}/{code}",
            None,
            label="Nager.Date 节假日",
        )
        if not isinstance(data, list):
            return None
        rows = []
        for row in data:
            if not isinstance(row, dict) or not row.get("date"):
                continue
            rows.append(
                {
                    "date": str(row.get("date"))[:10],
                    "local_name": row.get("localName") or row.get("name"),
                    "name": row.get("name"),
                    "country_code": row.get("countryCode") or code,
                    "global": bool(row.get("global", True)),
                }
            )
        rows.sort(key=lambda item: item["date"])
        _cache_set(self._cache, key, rows)
        return rows

    def on_date(self, date_str: str, country: str = "CN") -> dict | None:
        date_value = _valid_date(date_str)
        if date_value is None:
            return None
        rows = self.holidays(country, int(date_value[:4]))
        for row in rows or []:
            if row["date"] == date_value:
                return {**row, "source": "nager_date", "source_label": "Nager.Date"}
        return None


class TravelAdviceClient:
    """GOV.UK Content API（FCDO 海外旅行安全提醒，免 Key，官方公开内容）。"""

    source = "gov_uk_fcdo"
    source_label = "UK FCDO Travel Advice"

    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float | None = None,
    ) -> None:
        self._enabled = bool(settings.public_data_enabled and settings.travel_advisories_enabled)
        self._http = http or httpx.Client(
            timeout=float(settings.public_data_timeout_seconds),
            headers=_client_headers(),
            follow_redirects=True,
        )
        self._ttl = (
            float(cache_ttl_seconds)
            if cache_ttl_seconds is not None
            else max(3600.0, float(settings.public_data_cache_ttl_seconds))
        )
        self._cache: dict[Any, tuple[float, Any]] = {}

    @property
    def enabled(self) -> bool:
        return self._enabled

    def advice(self, country_slug: str) -> dict | None:
        if not self._enabled:
            return None
        slug = str(country_slug or "").strip().lower()
        if not SLUG_RE.match(slug):
            return None
        cached = _cache_get(self._cache, slug, self._ttl)
        if cached is not None:
            return cached
        data = _json_get(
            self._http,
            f"{GOVUK_TRAVEL_ADVICE_URL}/{slug}",
            None,
            label="GOV.UK 旅行建议",
        )
        if not isinstance(data, dict) or not data.get("title"):
            return None
        details = data.get("details") if isinstance(data.get("details"), dict) else {}
        alert_status = details.get("alert_status")
        if isinstance(alert_status, list):
            alert_text = "；".join(str(item) for item in alert_status if str(item).strip())
        else:
            alert_text = str(alert_status or "")
        result = {
            "country_slug": slug,
            "title": str(data.get("title"))[:160],
            "description": str(data.get("description") or "")[:500],
            "updated_at": data.get("public_updated_at") or details.get("updated_at"),
            "reviewed_at": details.get("reviewed_at"),
            "alert_status": alert_text[:300],
            "url": f"https://www.gov.uk/foreign-travel-advice/{slug}",
            "source": self.source,
            "source_label": self.source_label,
            "fetched_at": _fetched_at(),
        }
        _cache_set(self._cache, slug, result)
        return result


__all__ = [
    "AmapWebClient",
    "AviationWeatherClient",
    "FxRateClient",
    "HolidayClient",
    "OpenMeteoClient",
    "OpenSkyClient",
    "TravelAdviceClient",
    "WMO_WEATHER_CODES",
]
