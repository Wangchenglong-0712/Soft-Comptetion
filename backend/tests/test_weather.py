"""高德天气客户端测试：MockTransport 模拟，绝不触网。"""

import httpx

from app.config import Settings
from app.services.weather import AmapWeatherClient


def _amap_response(casts: list[dict]) -> dict:
    return {
        "status": "1",
        "count": "1",
        "info": "OK",
        "infocode": "10000",
        "forecasts": [{"city": "福州市", "adcode": "350100", "casts": casts}],
    }


def _cast(date: str, day: str = "晴", night: str = "晴", high: str = "25", low: str = "12") -> dict:
    return {
        "date": date,
        "week": "2",
        "dayweather": day,
        "nightweather": night,
        "daytemp": high,
        "nighttemp": low,
    }


def make_client(handler) -> tuple[AmapWeatherClient, list[httpx.Request]]:
    captured: list[httpx.Request] = []
    settings = Settings(gaode_api_key="gaode-test-key")

    def wrapped(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return handler(request)

    http = httpx.Client(transport=httpx.MockTransport(wrapped), base_url="https://restapi.amap.com")
    return AmapWeatherClient(settings, http), captured


def test_forecast_brief_formats_weather():
    client, _ = make_client(
        lambda req: httpx.Response(
            200, json=_amap_response([_cast("2026-12-22", day="晴", night="多云", high="25", low="12")])
        )
    )
    brief = client.forecast_brief("350100", "2026-12-22")
    assert brief == "晴转多云 12~25°C"


def test_forecast_brief_day_equals_night():
    client, _ = make_client(
        lambda req: httpx.Response(200, json=_amap_response([_cast("2026-12-22")]))
    )
    assert client.forecast_brief("350100", "2026-12-22") == "晴 12~25°C"


def test_date_outside_forecast_returns_none():
    client, _ = make_client(
        lambda req: httpx.Response(200, json=_amap_response([_cast("2026-12-22")]))
    )
    assert client.forecast_brief("350100", "2027-02-14") is None


def test_amap_error_status_returns_none():
    client, _ = make_client(lambda req: httpx.Response(200, json={"status": "0"}))
    assert client.forecast_brief("350100", "2026-12-22") is None


def test_http_failure_returns_none():
    client, _ = make_client(lambda req: httpx.Response(500))
    assert client.forecast_brief("350100", "2026-12-22") is None


def test_no_key_returns_none():
    settings = Settings(gaode_api_key=None)
    client = AmapWeatherClient(settings)
    assert client.forecast_brief("350100", "2026-12-22") is None


def test_cache_limits_requests():
    """TTL 缓存：同城市两次查询只发一次请求。"""
    calls: list[int] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=_amap_response([_cast("2026-12-22")]))

    client, captured = make_client(handler)
    client.forecast_brief("350100", "2026-12-22")
    client.forecast_brief("350100", "2026-12-22")
    assert len(captured) == 1
    # 请求带了正确的 key 与 adcode
    assert "gaode-test-key" in str(captured[0].url)
    assert "city=350100" in str(captured[0].url)
    assert "extensions=all" in str(captured[0].url)
