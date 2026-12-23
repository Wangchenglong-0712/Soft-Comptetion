"""免 Key / 复用已有 Key 的公开数据源测试（全 MockTransport，零网络）。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from app.config import Settings
from app.models import DelegationOrder, FlightOfferSnapshot
from app.services.airports import AirportDirectory
from app.services.clock import now_utc
from app.services.public_sources import (
    AmapWebClient,
    AviationWeatherClient,
    FxRateClient,
    HolidayClient,
    OpenMeteoClient,
    OpenSkyClient,
    TravelAdviceClient,
)
from app.services.travel_intel import TravelIntelService
from app.services.trip_planning import TripPlanningService

BASE_SETTINGS = {
    "_env_file": None,
    "database_url": "sqlite://",
    "public_data_enabled": True,
    "public_data_timeout_seconds": 2.0,
    "public_data_cache_ttl_seconds": 600.0,
    "gaode_api_key": "test-amap-key",
    "real_flight_enabled": False,
    "background_sweeper_enabled": False,
}


def make_settings(**overrides) -> Settings:
    data = dict(BASE_SETTINGS)
    data.update(overrides)
    return Settings(**data)


def mock_http(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler), timeout=2.0)


SAMPLE_AIRPORTS = {
    "meta": {
        "generated": "2026-12-23",
        "count": 3,
        "sources": [{"name": "OurAirports"}, {"name": "OpenFlights"}],
    },
    "airports": [
        {
            "iata": "FOC",
            "icao": "ZSFZ",
            "name": "Fuzhou Changle International Airport",
            "city": "Fuzhou",
            "country": "CN",
            "lat": 25.9351,
            "lon": 119.6633,
            "tz": "Asia/Shanghai",
            "tz_offset": 8,
            "scheduled": True,
        },
        {
            "iata": "CTU",
            "icao": "ZUUU",
            "name": "Chengdu Shuangliu International Airport",
            "city": "Chengdu",
            "country": "CN",
            "lat": 30.5785,
            "lon": 103.9471,
            "tz": "Asia/Shanghai",
            "tz_offset": 8,
            "scheduled": True,
        },
        {
            "iata": "ZZZ",
            "icao": "ZZZZ",
            "name": "Bad Zone Airport",
            "city": "Nowhere",
            "country": "CN",
            "lat": 1.0,
            "lon": 2.0,
            "tz": "Bad/Zone",
            "tz_offset": 8,
            "scheduled": False,
        },
        {
            "iata": "BAD",
            "icao": "BADX",
            "name": "Out Of Range",
            "city": "Nowhere",
            "country": "CN",
            "lat": 999.0,
            "lon": 2.0,
            "tz": "Asia/Shanghai",
            "tz_offset": 8,
            "scheduled": True,
        },
    ],
}


def _open_meteo_handler(calls: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if request.url.path == "/v1/forecast":
            return httpx.Response(
                200,
                json={
                    "timezone": "Asia/Shanghai",
                    "latitude": 26.07,
                    "longitude": 119.3,
                    "daily": {
                        "time": ["2027-01-15"],
                        "weather_code": [3],
                        "temperature_2m_max": [22.6],
                        "temperature_2m_min": [11.2],
                        "precipitation_probability_max": [69.4],
                        "wind_speed_10m_max": [9.5],
                    },
                },
            )
        if request.url.path == "/v1/air-quality":
            return httpx.Response(
                200,
                json={
                    "current": {
                        "time": "2026-12-23T15:00",
                        "pm2_5": 21.6,
                        "us_aqi": 159.2,
                    }
                },
            )
        if request.url.path == "/v1/search":
            return httpx.Response(
                200,
                json={
                    "results": [
                        {
                            "name": "Osaka",
                            "country": "Japan",
                            "admin1": "Osaka",
                            "latitude": 34.6937,
                            "longitude": 135.5023,
                            "timezone": "Asia/Tokyo",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    return handler


# ---------- 机场目录 ----------


def test_airport_directory_lookup_search_nearest_city_and_timezone(tmp_path):
    directory = AirportDirectory(payload=SAMPLE_AIRPORTS)
    assert directory.describe()["count"] == 3  # 越界坐标被过滤
    assert directory.lookup("foc")["name"].startswith("Fuzhou")
    assert directory.lookup("ZSFZ")["iata"] == "FOC"
    assert directory.lookup("") is None and directory.lookup("NOPE") is None
    assert directory.search("FOC")[0]["iata"] == "FOC"
    assert directory.search("fuzhou")[0]["iata"] == "FOC"
    assert directory.search("") == []
    assert directory.airport_for_city("成都天府")["iata"] == "CTU"
    assert directory.resolve("福州")["iata"] == "FOC"
    nearest = directory.nearest(25.9, 119.6, limit=1)
    assert nearest and nearest[0]["iata"] == "FOC" and nearest[0]["distance_km"] < 50
    assert directory.timezone_for("FOC") == "Asia/Shanghai"
    local = directory.local_time("FOC", now=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    assert local["local_time"] == "2026-01-01 08:00"
    assert local["utc_offset_hours"] == 8.0
    # 坏时区名回退 tz_offset
    fallback = directory.local_time("ZZZ", now=datetime(2026, 1, 1, 0, 0, tzinfo=timezone.utc))
    assert fallback and fallback["tz"] == "UTC+8"
    # 损坏/缺失文件优雅降级
    missing = AirportDirectory(path=tmp_path / "missing.json")
    assert missing.describe()["count"] == 0
    assert missing.lookup("FOC") is None
    # 仓库自带真实数据可用
    bundled = AirportDirectory()
    assert bundled.describe()["count"] > 1000
    assert bundled.lookup("FOC")["icao"] == "ZSFZ"
    assert "Asia/Shanghai" == bundled.timezone_for("FOC")


# ---------- Open-Meteo ----------


def test_open_meteo_forecast_air_quality_geocode_cache_and_errors():
    calls: list[str] = []
    client = OpenMeteoClient(make_settings(), mock_http(_open_meteo_handler(calls)))
    item = client.forecast_for_date(26.07, 119.3, "2027-01-15")
    assert item["weather"] == "阴" and item["temp_min"] == 11.2 and item["temp_max"] == 22.6
    assert item["source"] == "open_meteo" and item["source_label"] == "Open-Meteo"
    assert client.forecast_brief(26.07, 119.3, "2027-01-15") == "阴 11~23°C"
    assert len(calls) == 1  # 第二次命中缓存
    air = client.air_quality(26.07, 119.3)
    assert air["pm2_5"] == 21.6 and air["us_aqi"] == 159.0 and air["level"] == "中度污染"
    geo = client.geocode("大阪")
    assert geo["latitude"] == 34.6937 and geo["longitude"] == 135.5023
    assert client.forecast_for_date(26.07, 119.3, "not-a-date") is None
    # 日期不在返回序列
    empty_client = OpenMeteoClient(
        make_settings(),
        mock_http(lambda req: httpx.Response(200, json={"daily": {"time": ["2027-01-16"]}})),
    )
    assert empty_client.forecast_for_date(1.0, 2.0, "2027-01-15") is None
    broken = OpenMeteoClient(make_settings(), mock_http(lambda req: httpx.Response(500)))
    assert broken.forecast_for_date(1.0, 2.0, "2027-01-15") is None
    assert broken.air_quality(1.0, 2.0) is None
    assert broken.geocode("x") is None
    disabled = OpenMeteoClient(make_settings(open_meteo_enabled=False), mock_http(_open_meteo_handler([])))
    assert disabled.enabled is False
    assert disabled.forecast_for_date(1.0, 2.0, "2027-01-15") is None
    # 空 daily / 异常 weather_code / 缺字段
    weird = OpenMeteoClient(
        make_settings(),
        mock_http(
            lambda req: httpx.Response(
                200,
                json={
                    "daily": {
                        "time": ["2027-01-15"],
                        "weather_code": ["x"],
                        "temperature_2m_max": [None],
                        "temperature_2m_min": [None],
                        "precipitation_probability_max": [],
                        "wind_speed_10m_max": [],
                    }
                },
            )
        ),
    )
    weird_item = weird.forecast_for_date(1.0, 2.0, "2027-01-15")
    assert weird_item["weather"] == "天气未知" and weird_item["temp_max"] is None
    assert weird.forecast_brief(1.0, 2.0, "2027-01-15") == "天气未知"


# ---------- NOAA 航空气象 ----------


def test_aviation_weather_metar_taf_cache_and_errors():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if request.url.path == "/api/data/metar":
            return httpx.Response(
                200,
                json=[
                    {
                        "rawOb": "METAR ZSFZ 230600Z 02004MPS 9999 FEW030 22/15 Q1020",
                        "reportTime": "2026-12-23T06:00:00.000Z",
                        "name": "Fuzhou/Changle Intl",
                        "temp": 22,
                        "dewp": 15,
                        "wspd": 8,
                        "wdir": 20,
                        "visib": "6+",
                        "fltCat": "VFR",
                    }
                ],
            )
        if request.url.path == "/api/data/taf":
            return httpx.Response(
                200,
                json=[
                    {
                        "rawTAF": "TAF ZSFZ 230305Z 2306/2406 03004MPS 6000 BKN020",
                        "issueTime": "2026-12-23T03:05:00.000Z",
                        "validTimeFrom": 1798005600,
                        "validTimeTo": 1798092000,
                    }
                ],
            )
        return httpx.Response(404)

    client = AviationWeatherClient(make_settings(), mock_http(handler))
    metar = client.metar("zsfz")
    assert metar["raw"].startswith("METAR ZSFZ") and metar["temperature_c"] == 22
    assert metar["flight_category"] == "VFR"
    taf = client.taf("ZSFZ")
    assert taf["raw"].startswith("TAF ZSFZ") and taf["valid_to"] == 1798092000
    client.metar("ZSFZ")
    assert len(calls) == 2  # 缓存
    assert client.metar("!!") is None
    empty = AviationWeatherClient(make_settings(), mock_http(lambda req: httpx.Response(200, json=[])))
    assert empty.metar("ZSFZ") is None
    broken = AviationWeatherClient(make_settings(), mock_http(lambda req: httpx.Response(500)))
    assert broken.metar("ZSFZ") is None and broken.taf("ZSFZ") is None
    disabled = AviationWeatherClient(make_settings(noaa_weather_enabled=False), mock_http(handler))
    assert disabled.enabled is False and disabled.metar("ZSFZ") is None


# ---------- OpenSky ----------


def test_opensky_states_filter_bbox_cache_and_errors():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "time": 1798008327,
                "states": [
                    ["7809b5", "CXA8664 ", "China", 1, 2, 119.3, 26.1, 9000, False, 230, 45, 0, None, 10200, "3373"],
                    ["abc123", "CES5101 ", "China", 1, 2, 119.4, 26.2, 8000, False, 220, 90, 0, None, 9000, "1234"],
                ],
            },
        )

    client = OpenSkyClient(make_settings(), mock_http(handler))
    all_states = client.states_in_bbox(25.5, 118.5, 26.5, 120.0)
    assert all_states["count"] == 2
    state = all_states["states"][0]
    assert state["callsign"] == "CXA8664" and state["squawk"] == "3373"
    filtered = client.near_airport(25.9, 119.6, callsign="CES5101")
    assert filtered["count"] == 1 and filtered["states"][0]["callsign"] == "CES5101"
    client.near_airport(25.9, 119.6, callsign="CES5101")
    assert len(calls) == 2  # 同 bbox + callsign 命中缓存
    assert client.states_in_bbox(10, 10, 5, 20) is None  # 非法边界
    empty = OpenSkyClient(make_settings(), mock_http(lambda req: httpx.Response(200, json={})))
    assert empty.states_in_bbox(25.5, 118.5, 26.5, 120.0) is None
    broken = OpenSkyClient(make_settings(), mock_http(lambda req: httpx.Response(429)))
    assert broken.states_in_bbox(25.5, 118.5, 26.5, 120.0) is None
    disabled = OpenSkyClient(make_settings(opensky_enabled=False), mock_http(handler))
    assert disabled.enabled is False
    assert disabled.near_airport(25.9, 119.6) is None


# ---------- 高德 Web 服务扩展 ----------


def test_amap_web_route_poi_geocode_cache_and_errors():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        assert request.url.params.get("key") == "test-amap-key"
        if request.url.path == "/v3/direction/driving":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "info": "OK",
                    "route": {
                        "paths": [
                            {
                                "distance": "18500",
                                "duration": "1500",
                            }
                        ]
                    },
                },
            )
        if request.url.path == "/v3/place/text":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "info": "OK",
                    "pois": [
                        {
                            "name": "春熙路",
                            "address": "锦江区",
                            "type": "购物",
                            "cityname": "成都市",
                            "location": "104.081,30.657",
                        }
                    ],
                },
            )
        if request.url.path == "/v3/geocode/geo":
            return httpx.Response(
                200,
                json={
                    "status": "1",
                    "info": "OK",
                    "geocodes": [
                        {
                            "formatted_address": "四川省成都市武侯区",
                            "city": "成都市",
                            "adcode": "510100",
                            "location": "104.043,30.642",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    client = AmapWebClient(make_settings(), mock_http(handler))
    route = client.route((30.5728, 104.0668), (30.657, 104.081))
    assert route["distance_km"] == 18.5 and route["duration_minutes"] == 25
    assert route["source_label"] == "高德地图"
    client.route((30.5728, 104.0668), (30.657, 104.081))
    assert calls.count("/v3/direction/driving") == 1
    assert client.route((30.5, 104.0), (30.6, 104.1), mode="transit") is None
    pois = client.poi_search("春熙路", city="成都")
    assert pois[0]["name"] == "春熙路" and pois[0]["latitude"] == 30.657
    assert client.poi_search("") == []
    geo = client.geocode("春熙路", city="成都")
    assert geo["latitude"] == 30.642 and geo["longitude"] == 104.043
    assert client.geocode("") is None
    bad = AmapWebClient(
        make_settings(),
        mock_http(lambda req: httpx.Response(200, json={"status": "0", "info": "DAILY_QUERY_OVER_LIMIT"})),
    )
    assert bad.route((30.5, 104.0), (30.6, 104.1)) is None
    assert bad.poi_search("火锅") == []
    assert bad.geocode("成都") is None
    broken = AmapWebClient(make_settings(), mock_http(lambda req: httpx.Response(500)))
    assert broken.route((30.5, 104.0), (30.6, 104.1)) is None
    no_key = AmapWebClient(make_settings(gaode_api_key=None), mock_http(handler))
    assert no_key.enabled is False and no_key.route((30.5, 104.0), (30.6, 104.1)) is None
    # 返回缺 paths/非法 location
    empty = AmapWebClient(
        make_settings(),
        mock_http(
            lambda req: httpx.Response(
                200,
                json={"status": "1", "route": {"paths": []}, "pois": [], "geocodes": [{"location": "bad"}]},
            )
        ),
    )
    assert empty.route((30.5, 104.0), (30.6, 104.1)) is None
    assert empty.geocode("x") is None


# ---------- 汇率 ----------


def test_fx_primary_fallback_convert_cache_and_errors():
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.host)
        if request.url.host == "api.frankfurter.app":
            return httpx.Response(200, json={"amount": 1.0, "base": "USD", "date": "2026-12-22", "rates": {"CNY": 6.7065}})
        return httpx.Response(
            200,
            json={
                "result": "success",
                "time_last_update_utc": "Wed, 23 Dec 2026 00:00:01 +0000",
                "rates": {"CNY": 6.7, "JPY": 150.2},
            },
        )

    client = FxRateClient(make_settings(), mock_http(handler))
    latest = client.latest("usd", "cny")
    assert latest["rate"] == 6.7065 and latest["source"] == "frankfurter"
    assert client.latest("USD", "CNY")["rate"] == 6.7065
    assert len(calls) == 1
    converted = client.convert(100, "USD", "CNY")
    assert converted["converted"] == 670.65
    identity = client.latest("CNY", "CNY")
    assert identity["rate"] == 1.0 and identity["source"] == "identity"
    assert client.latest("US", "CNY") is None
    # Frankfurter 失败 → open.er-api 备用
    def fallback(req: httpx.Request) -> httpx.Response:
        if req.url.host == "api.frankfurter.app":
            return httpx.Response(500)
        return httpx.Response(
            200,
            json={"result": "success", "rates": {"JPY": 150.2}},
        )

    fallback_client = FxRateClient(make_settings(), mock_http(fallback))
    jpy = fallback_client.latest("USD", "JPY")
    assert jpy["rate"] == 150.2 and jpy["source"] == "open_er_api"
    both_down = FxRateClient(make_settings(), mock_http(lambda req: httpx.Response(500)))
    assert both_down.latest("USD", "CNY") is None
    assert both_down.convert(10, "USD", "CNY") is None
    disabled = FxRateClient(make_settings(fx_rates_enabled=False), mock_http(handler))
    assert disabled.enabled is False and disabled.latest("USD", "CNY") is None


# ---------- 节假日 / 旅行建议 ----------


def test_holiday_client_parse_cache_204_and_errors():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            json=[
                {"date": "2027-01-01", "localName": "元旦", "name": "New Year's Day", "countryCode": "CN", "global": True},
                {"date": "2027-02-06", "localName": "春节", "name": "Spring Festival", "countryCode": "CN", "global": False},
            ],
        )

    client = HolidayClient(make_settings(), mock_http(handler))
    rows = client.holidays("cn", 2027)
    assert [r["date"] for r in rows] == ["2027-01-01", "2027-02-06"]
    on_day = client.on_date("2027-01-01", "CN")
    assert on_day["local_name"] == "元旦" and on_day["source_label"] == "Nager.Date"
    assert client.on_date("2027-01-02", "CN") is None
    assert client.on_date("bad", "CN") is None
    client.holidays("CN", 2027)
    assert len(calls) == 1
    assert client.holidays("C", 2027) is None
    assert client.holidays("CN", 1800) is None
    empty = HolidayClient(make_settings(), mock_http(lambda req: httpx.Response(204)))
    assert empty.holidays("CN", 2027) == []
    broken = HolidayClient(make_settings(), mock_http(lambda req: httpx.Response(500)))
    assert broken.holidays("CN", 2027) is None
    disabled = HolidayClient(make_settings(holidays_enabled=False), mock_http(handler))
    assert disabled.enabled is False and disabled.holidays("CN", 2027) is None


def test_travel_advice_client_parse_cache_and_errors():
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(
            200,
            json={
                "title": "Japan travel advice",
                "description": "Safety and security guidance",
                "public_updated_at": "2026-12-19T08:06:07+00:00",
                "details": {
                    "alert_status": ["地震提示"],
                    "reviewed_at": "2026-12-18T00:00:00+00:00",
                },
            },
        )

    client = TravelAdviceClient(make_settings(), mock_http(handler))
    advice = client.advice("Japan")
    assert advice["country_slug"] == "japan" and advice["alert_status"] == "地震提示"
    assert advice["url"].endswith("/japan")
    client.advice("japan")
    assert len(calls) == 1
    assert client.advice("bad slug!") is None
    not_found = TravelAdviceClient(make_settings(), mock_http(lambda req: httpx.Response(404)))
    assert not_found.advice("japan") is None
    disabled = TravelAdviceClient(make_settings(travel_advisories_enabled=False), mock_http(handler))
    assert disabled.enabled is False and disabled.advice("japan") is None


# ---------- 统一情报服务 ----------


def _full_mock_service() -> TravelIntelService:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(f"{request.url.host}{request.url.path}")
        path = request.url.path
        if path == "/v1/forecast":
            date = request.url.params.get("start_date") or "2027-01-15"
            return httpx.Response(
                200,
                json={
                    "timezone": "Asia/Shanghai",
                    "daily": {
                        "time": [date],
                        "weather_code": [2],
                        "temperature_2m_max": [20.4],
                        "temperature_2m_min": [12.1],
                        "precipitation_probability_max": [10],
                        "wind_speed_10m_max": [5],
                    },
                },
            )
        if path == "/v1/air-quality":
            return httpx.Response(200, json={"current": {"pm2_5": 12.0, "us_aqi": 55}})
        if path == "/v1/search":
            name = request.url.params.get("name") or ""
            if name in {"大阪", "Osaka"}:
                return httpx.Response(
                    200,
                    json={"results": [{"name": "Osaka", "latitude": 34.6937, "longitude": 135.5023}]},
                )
            return httpx.Response(200, json={"results": []})
        if path == "/api/data/metar":
            return httpx.Response(200, json=[{"rawOb": "METAR ZSFZ 230600Z 9999 22/15", "reportTime": "t"}])
        if path == "/api/data/taf":
            return httpx.Response(200, json=[{"rawTAF": "TAF ZSFZ 230305Z 2306/2406", "issueTime": "t"}])
        if path == "/api/states/all":
            return httpx.Response(
                200,
                json={"time": 1, "states": [["abc", "MF8101 ", "China", 1, 2, 119.6, 25.9, 9000, False, 200, 45, 0, None, 9500, "1234"]]},
            )
        if path == "/v3/direction/driving":
            return httpx.Response(
                200,
                json={"status": "1", "route": {"paths": [{"distance": "45000", "duration": "3600"}]}},
            )
        if path == "/v3/place/text":
            return httpx.Response(
                200,
                json={"status": "1", "pois": [{"name": "春熙路", "address": "锦江区", "location": "104.081,30.657"}]},
            )
        if path == "/v3/geocode/geo":
            return httpx.Response(
                200,
                json={"status": "1", "geocodes": [{"formatted_address": "成都", "location": "104.043,30.642"}]},
            )
        if path == "/latest":
            if request.url.host == "api.frankfurter.app":
                quote = request.url.params.get("to")
                return httpx.Response(
                    200,
                    json={"date": "2026-12-22", "rates": {quote: 6.7 if quote == "CNY" else 150.2}},
                )
            return httpx.Response(200, json={"result": "success", "rates": {"CNY": 6.7, "JPY": 150.2}})
        if path.startswith("/v6/latest/"):
            return httpx.Response(200, json={"result": "success", "rates": {"CNY": 6.7, "JPY": 150.2}})
        if path.startswith("/api/v3/PublicHolidays/"):
            return httpx.Response(
                200,
                json=[{"date": "2027-01-01", "localName": "元旦", "name": "New Year's Day", "countryCode": "CN"}],
            )
        if path.startswith("/api/content/foreign-travel-advice/"):
            return httpx.Response(
                200,
                json={"title": "Japan travel advice", "description": "d", "public_updated_at": "2026-12-19", "details": {"alert_status": "无"}},
            )
        return httpx.Response(404)

    settings = make_settings()
    http = mock_http(handler)
    airports = AirportDirectory(payload=SAMPLE_AIRPORTS)
    return TravelIntelService(
        settings,
        airports=airports,
        open_meteo=OpenMeteoClient(settings, http),
        aviation_weather=AviationWeatherClient(settings, http),
        opensky=OpenSkyClient(settings, http),
        amap_web=AmapWebClient(settings, http),
        fx=FxRateClient(settings, http),
        holidays=HolidayClient(settings, http),
        travel_advice=TravelAdviceClient(settings, http),
    )


def test_travel_intel_service_status_and_individual_lookups():
    service = _full_mock_service()
    status = service.status()
    assert status["enabled"] is True
    assert set(status["sources"]) >= {
        "open_meteo", "noaa_awc", "opensky", "amap_web", "fx_rates", "holidays", "travel_advisories", "airports"
    }
    assert "test-amap-key" not in json.dumps(status, ensure_ascii=False)
    assert service.airport_info("FOC")["airport"]["icao"] == "ZSFZ"
    assert service.airport_info("NOPE") is None
    assert service.airports_search("Fuzhou")[0]["iata"] == "FOC"
    weather = service.weather_for_city("福州", "2027-01-15")
    assert weather["brief"] == "多云 12~20°C" and weather["air_quality"]["level"] == "良"
    assert weather["forecast"]["source_label"] == "Open-Meteo"
    assert service.weather_brief("FOC", "2027-01-15") == "多云 12~20°C"
    assert service.weather_brief("未知地点", "2027-01-15") is None
    assert service.metar("FOC")["raw"].startswith("METAR ZSFZ")
    assert service.taf("ZSFZ")["raw"].startswith("TAF ZSFZ")
    aw = service.airport_weather("福州")
    assert aw["metar"] and aw["taf"] and aw["airport"]["iata"] == "FOC"
    assert service.airport_weather("unknown place") is None
    status_data = service.flight_status("FOC", "MF8101")
    assert status_data["states"][0]["callsign"] == "MF8101"
    assert service.flight_status("NOPE") is None
    route = service.ground_route("福州", "成都")
    assert route["route"]["distance_km"] == 45.0
    assert service.ground_route("NOPE", "成都") is None
    transfer = service.airport_transfer("福州")
    assert transfer["airport"]["iata"] == "FOC" and transfer["route"]["duration_minutes"] == 60
    assert service.airport_transfer("NOPE") is None
    assert service.poi_search("春熙路", city="成都")[0]["name"] == "春熙路"
    assert service.geocode("成都", city="成都")["formatted_address"] == "成都"
    fx = service.fx_latest("USD", "JPY")
    assert fx["rate"] == 150.2
    assert service.fx_convert(100, "USD", "CNY")["converted"] == 670.0
    holidays = service.holidays("CN", 2027)
    assert holidays[0]["local_name"] == "元旦"
    assert service.holiday_on("2027-01-01", "CN")["source_label"] == "Nager.Date"
    assert service.travel_advice("japan")["title"] == "Japan travel advice"


def test_travel_intel_trip_context_aggregates_domestic_and_international(monkeypatch):
    service = _full_mock_service()
    ctx = service.trip_context("福州-成都", "2027-01-01", flight_no="MF8101")
    assert ctx["route"] == "福州-成都"
    assert ctx["destination"]["weather"]["brief"] == "多云 12~20°C"
    assert ctx["destination"]["metar"]["type"] == "METAR"
    assert ctx["destination"]["taf"]["type"] == "TAF"
    assert ctx["ground_transfer"]["airport"]["iata"] == "CTU"  # mock 不区分城市映射
    assert ctx["holiday"]["local_name"] == "元旦"
    assert ctx["flight_status"]["count"] == 1
    assert "Open-Meteo" in ctx["sources"] and "NOAA Aviation Weather" in ctx["sources"]
    assert "OurAirports + OpenFlights" in ctx["sources"]
    assert ctx["fx"] is None
    # 往返 + 国际航线：天气回程 + 汇率
    ctx_intl = service.trip_context("福州-东京", "2027-01-01", back_date="2027-01-20")
    assert ctx_intl["weather_back"]["brief"] == "多云 12~20°C"
    assert ctx_intl["fx"]["quote"] == "JPY"
    # 空/异常输入
    assert service.trip_context("", "2027-01-15") is None
    assert service.trip_context("福州-成都", "bad-date") is not None
    # 整个服务关闭
    disabled_settings = make_settings(public_data_enabled=False)
    disabled = TravelIntelService(disabled_settings, airports=AirportDirectory(payload=SAMPLE_AIRPORTS))
    assert disabled.enabled is False
    assert disabled.trip_context("福州-成都", "2027-01-15") is None
    assert disabled.weather_for_city("福州", "2027-01-15") is None
    assert disabled.fx_latest() is None and disabled.holidays() is None and disabled.travel_advice("japan") is None
    assert disabled.metar("FOC") is None and disabled.taf("FOC") is None
    assert disabled.flight_status("FOC") is None and disabled.ground_route("福州", "成都") is None
    assert disabled.poi_search("x") == [] and disabled.geocode("x") is None


# ---------- API 路由 ----------


def _install_intel(runtime):
    service = _full_mock_service()
    runtime.intel = service
    runtime.trip_planning._intel = service
    runtime.reminder_assistant._intel = service
    runtime.card_generator._intel = service
    return service


def test_intel_api_endpoints(user_client, runtime):
    _install_intel(runtime)
    assert user_client.get("/api/intel/status").json()["enabled"] is True
    assert user_client.get("/api/intel/airports/search", params={"q": "FOC"}).json()["results"][0]["iata"] == "FOC"
    assert user_client.get("/api/intel/airports/FOC").json()["airport"]["icao"] == "ZSFZ"
    assert user_client.get("/api/intel/airports/NOPE").status_code == 404
    weather = user_client.get("/api/intel/weather", params={"city": "福州", "date": "2027-01-15"}).json()
    assert weather["available"] is True and weather["weather"]["brief"] == "多云 12~20°C"
    assert user_client.get("/api/intel/weather", params={"city": "福州", "date": "bad"}).status_code == 422
    assert user_client.get("/api/intel/airport-weather", params={"station": "FOC"}).json()["available"] is True
    assert user_client.get("/api/intel/metar", params={"station": "FOC"}).json()["metar"]["type"] == "METAR"
    assert user_client.get("/api/intel/taf", params={"station": "FOC"}).json()["taf"]["type"] == "TAF"
    assert user_client.get("/api/intel/flight-status", params={"airport": "FOC", "callsign": "MF"}).json()["available"] is True
    route = user_client.get("/api/intel/route", params={"origin": "福州", "destination": "成都"}).json()
    assert route["route"]["route"]["distance_km"] == 45.0
    assert user_client.get("/api/intel/route", params={"origin": "福州", "destination": "成都", "mode": "fly"}).status_code == 422
    assert user_client.get("/api/intel/poi", params={"q": "春熙路", "city": "成都"}).json()["results"][0]["name"] == "春熙路"
    assert user_client.get("/api/intel/geocode", params={"address": "成都"}).json()["geocode"]["latitude"] == 30.642
    fx = user_client.get("/api/intel/fx", params={"base": "USD", "quote": "CNY", "amount": 10}).json()
    assert fx["available"] is True and fx["fx"]["converted"] == 67.0
    assert user_client.get("/api/intel/fx", params={"base": "USD", "quote": "CNY"}).json()["fx"]["rate"] == 6.7
    assert user_client.get("/api/intel/fx", params={"base": "US", "quote": "CNY"}).status_code == 422
    holidays = user_client.get("/api/intel/holidays", params={"country": "CN", "year": 2027}).json()
    assert holidays["available"] is True and holidays["holidays"][0]["local_name"] == "元旦"
    advice = user_client.get("/api/intel/travel-advice", params={"country": "japan"}).json()
    assert advice["available"] is True and advice["advice"]["title"] == "Japan travel advice"
    status = user_client.get("/api/status").json()
    assert status["public_data"]["enabled"] is True
    assert "test-amap-key" not in json.dumps(status, ensure_ascii=False)


def test_intel_order_endpoint_ownership_and_flow(user_client, runtime):
    service = _install_intel(runtime)
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    order = user_client.post(
        "/api/orders",
        json={
            "user_id": reg["user_id"],
            "target": "福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-01-15", "live_only": "true"},
            "quantity": 1,
            "budget_max": 1000,
        },
        headers=headers,
    ).json()["order"]
    with runtime.session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route="福州-成都",
                date="2027-01-15",
                flight_no="MF8101",
                airline="厦航",
                journey_type="直达",
                depart_time="19:30",
                cabin_class="经济舱",
                seats=3,
                price=760,
                price_basis="final",
                source="flyai",
                observed_at=now_utc(),
            )
        )
    res = user_client.get(f"/api/intel/orders/{order['id']}", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["available"] is True
    assert body["intel"]["flight_status"]["count"] == 1
    assert user_client.get(f"/api/intel/orders/{order['id']}").status_code == 401
    other = user_client.post("/api/users/register").json()
    other_h = {"X-User-Id": other["user_id"], "X-User-Secret": other["user_secret"]}
    assert user_client.get(f"/api/intel/orders/{order['id']}", headers=other_h).status_code == 404
    assert service.enabled is True


def test_intel_endpoints_return_503_when_public_data_disabled(user_client):
    # conftest runtime 默认关闭 public_data_enabled
    assert user_client.get("/api/intel/status").json()["enabled"] is False
    resp = user_client.get("/api/intel/weather", params={"city": "福州", "date": "2027-01-15"})
    assert resp.status_code == 503
    # 离线机场目录仍可用（无需外网）
    assert user_client.get("/api/intel/airports/search", params={"q": "FOC"}).status_code == 200


# ---------- 与现有行程/卡/提醒集成 ----------


def test_trip_planning_uses_intel_weather_and_ground_transfer(session_factory):
    service = _full_mock_service()
    settings = make_settings()
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id="u_intel",
            target="福州-成都",
            category="flight",
            conditions={"route": "福州-成都", "date": "2027-01-15", "live_only": "true"},
            quantity=1,
            budget_max=1200,
            valid_until=now_utc() + timedelta(days=5),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    planner = TripPlanningService(session_factory, settings, intel=service)
    result = planner.build_plan(order_id, notes="想吃火锅")
    facts = result["facts"]
    assert facts["live_intel"]["destination"]["weather"]["brief"] == "多云 12~20°C"
    assert facts["weather"] == "多云 12~20°C"
    assert "高德路径规划" in facts["map_note"]
    assert result["plan"]["source"] == "local_model"


def test_card_generator_and_reminder_use_intel_weather_fallback(session_factory):
    from app.engines.card_generator import CardGenerator
    from app.engines.rule_engine import MatchLevel, RuleResult
    from app.enums import EventChannel, EventSource, EventType, OrderCategory
    from app.models import MonitorEvent
    from app.services.reminder_assistant import ReminderAssistant
    from factories import make_order

    service = _full_mock_service()
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="福州-成都",
        conditions={"route": "福州-成都", "date": "2027-01-15", "live_only": "true"},
        quantity=1,
        budget_max=1200,
        allowed_channels=["official"],
    )
    assistant = ReminderAssistant(session_factory, None, weather_client=None, intel=service)
    assert assistant._weather_brief(order, "2027-01-15") == "多云 12~20°C"
    assert assistant._weather_brief(order, None) is None
    # 无 intel 时保持原行为
    plain = ReminderAssistant(session_factory, None, weather_client=None)
    assert plain._weather_brief(order, "2027-01-15") is None

    # 决策卡：未配置高德/无 adcode 时回退 Open-Meteo 天气
    gen = CardGenerator(now_fn=lambda: datetime(2026, 12, 20, 12, 0), intel=service)
    with session_factory.begin() as session:
        session.add(order)
        event_row = MonitorEvent(
            event_id="evt-intel-weather",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"flight_no": "MF8101", "route": "福州-成都", "date": "2027-01-15", "price": 780, "seats": 2},
        )
        session.add(event_row)
        session.flush()
        card = gen.generate(
            session,
            order,
            event_row,
            {
                "event_id": event_row.event_id,
                "source": "flight",
                "channel": "official",
                "type": "price_drop",
                "payload": {"flight_no": "MF8101", "route": "福州-成都", "date": "2027-01-15", "price": 780, "seats": 2},
            },
            RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[]),
        )
        assert card.weather == "多云 12~20°C"


def test_sync_reference_data_parsers_and_merge(tmp_path):
    import importlib.util

    script = Path(__file__).resolve().parents[1] / "scripts" / "sync_reference_data.py"
    spec = importlib.util.spec_from_file_location("sync_reference_data", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    our = module.parse_ourairports(
        "ident,iata_code,gps_code,type,name,municipality,iso_country,latitude_deg,longitude_deg,scheduled_service\n"
        "ZSFZ,FOC,ZSFZ,large_airport,Fuzhou Changle,Fuzhou,CN,25.935,119.663,yes\n"
        "XXXX,,XXXX,heliport,No IATA,,CN,1,2,no\n"
        "BAD,FOC,BAD,small_airport,Bad Coord,,CN,999,999,no\n"
    )
    assert len(our) == 1 and our[0]["iata"] == "FOC"
    open_rows = module.parse_openflights(
        '1,"Fuzhou Changle","Fuzhou","China","FOC","ZSFZ",25.935,119.663,14,8,"U","Asia/Shanghai","airport","x"\n'
        '2,"Old Airport","Old","Nowhere","\\N","\\N",0,0,0,0,"U","\\N","airport","x"\n'
    )
    merged = module.merge_airports(our, open_rows)
    assert merged[0]["tz"] == "Asia/Shanghai" and merged[0]["tz_offset"] == 8.0
    payload = module.build_payload(
        "ident,iata_code,gps_code,type,name,municipality,iso_country,latitude_deg,longitude_deg,scheduled_service\n"
        "ZSFZ,FOC,ZSFZ,large_airport,Fuzhou,Fuzhou,CN,25.935,119.663,yes\n",
        '1,"Fuzhou","Fuzhou","China","FOC","ZSFZ",25.935,119.663,14,8,"U","Asia/Shanghai","airport","x"\n',
    )
    assert payload["meta"]["count"] == 1
    our_file = tmp_path / "ourairports.csv"
    open_file = tmp_path / "openflights.dat"
    out = tmp_path / "airports.json"
    our_file.write_text(
        "ident,iata_code,gps_code,type,name,municipality,iso_country,latitude_deg,longitude_deg,scheduled_service\n"
        "ZSFZ,FOC,ZSFZ,large_airport,Fuzhou,Fuzhou,CN,25.935,119.663,yes\n",
        encoding="utf-8",
    )
    open_file.write_text(
        '1,"Fuzhou","Fuzhou","China","FOC","ZSFZ",25.935,119.663,14,8,"U","Asia/Shanghai","airport","x"\n',
        encoding="utf-8",
    )
    assert module.main(["--output", str(out), "--ourairports-file", str(our_file), "--openflights-file", str(open_file)]) == 0
    assert json.loads(out.read_text(encoding="utf-8"))["meta"]["count"] == 1
