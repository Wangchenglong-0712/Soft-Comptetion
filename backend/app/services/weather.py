"""高德天气客户端：决策卡的"真实世界"增强信息。

设计原则：天气是点缀不是依赖——任何失败（无 key/网络/预报范围外）
一律返回 None，绝不阻塞主链路；结果带 TTL 缓存，避免限频。
"""

from __future__ import annotations

import logging
import time

import httpx

from app.config import Settings

logger = logging.getLogger(__name__)

AMAP_WEATHER_URL = "https://restapi.amap.com/v3/weather/weatherInfo"


class AmapWeatherClient:
    def __init__(
        self,
        settings: Settings,
        http: httpx.Client | None = None,
        *,
        cache_ttl_seconds: float = 600.0,
    ) -> None:
        self._key = settings.gaode_api_key
        self._http = http or httpx.Client(timeout=5.0)
        self._ttl = cache_ttl_seconds
        self._cache: dict[str, tuple[float, dict | None]] = {}

    def forecast_brief(self, adcode: str, date_str: str | None) -> str | None:
        """目标日期天气摘要，如 "晴 12~25°C"；预报范围外或失败返回 None。"""
        if not self._key or not adcode or not date_str:
            return None
        data = self._forecast(adcode)
        if not data:
            return None
        forecasts = data.get("forecasts") or []
        if not forecasts:
            return None
        for cast in forecasts[0].get("casts") or []:
            if cast.get("date") == date_str:
                day = str(cast.get("dayweather") or "").strip()
                night = str(cast.get("nightweather") or "").strip()
                low = cast.get("nighttemp")
                high = cast.get("daytemp")
                if day and night and day != night:
                    weather = f"{day}转{night}"
                else:
                    weather = day or night
                if not weather:
                    return None
                if low and high:
                    return f"{weather} {low}~{high}°C"
                return weather
        return None  # 预报范围外（高德预报 4 天）

    def _forecast(self, adcode: str) -> dict | None:
        """查询预报（extensions=all），带 TTL 缓存。"""
        now = time.monotonic()
        cached = self._cache.get(adcode)
        if cached and now - cached[0] < self._ttl:
            return cached[1]
        try:
            resp = self._http.get(
                AMAP_WEATHER_URL,
                params={"city": adcode, "key": self._key, "extensions": "all"},
            )
            resp.raise_for_status()
            data = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("高德天气查询失败（忽略，不阻塞主链路）: %s", exc)
            return None
        if str(data.get("status")) != "1":
            logger.warning("高德天气返回异常状态: %r", data.get("status"))
            return None
        self._cache[adcode] = (now, data)
        return data
