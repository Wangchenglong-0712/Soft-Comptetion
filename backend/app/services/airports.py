"""离线机场/时区目录：OurAirports 机场主数据 + OpenFlights 时区（免 Key）。

数据文件由 `scripts/sync_reference_data.py` 生成并随仓库提供；
运行时只读本地 JSON，零网络、零新增依赖，未命中或数据损坏时优雅返回空结果。
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone as dt_timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from app.services.clock import now_utc
from app.services.flight_fees import great_circle_km

logger = logging.getLogger(__name__)

DEFAULT_DATA_PATH = Path(__file__).resolve().parents[1] / "data" / "airports.json"

# 中国常见通航城市 → 主要机场 IATA 列表（首个为主机场；用于按城市名联查机场/航行情报）
CITY_IATA: dict[str, list[str]] = {
    "北京": ["PEK", "PKX"],
    "上海": ["SHA", "PVG"],
    "天津": ["TSN"],
    "重庆": ["CKG"],
    "福州": ["FOC"],
    "厦门": ["XMN"],
    "泉州": ["JJN"],
    "杭州": ["HGH"],
    "宁波": ["NGB"],
    "南京": ["NKG"],
    "苏州": ["WUX"],
    "无锡": ["WUX"],
    "合肥": ["HFE"],
    "济南": ["TNA"],
    "青岛": ["TAO"],
    "南昌": ["KHN"],
    "温州": ["WNZ"],
    "广州": ["CAN"],
    "桂林": ["KWL"],
    "揭阳": ["SWA"],
    "深圳": ["SZX"],
    "珠海": ["ZUH"],
    "南宁": ["NNG"],
    "海口": ["HAK"],
    "三亚": ["SYX"],
    "香港": ["HKG"],
    "澳门": ["MFM"],
    "台北": ["TSA", "TPE"],
    "成都": ["CTU", "TFU"],
    "绵阳": ["MIG"],
    "泸州": ["LZO"],
    "宜宾": ["YBP"],
    "南充": ["NAO"],
    "万州": ["WXN"],
    "丽江": ["LJG"],
    "昆明": ["KMG"],
    "贵阳": ["KWE"],
    "拉萨": ["LXA"],
    "西安": ["XIY"],
    "兰州": ["LHW"],
    "西宁": ["XNN"],
    "银川": ["INC"],
    "乌鲁木齐": ["URC"],
    "武汉": ["WUH"],
    "长沙": ["CSX"],
    "郑州": ["CGO"],
    "太原": ["TYN"],
    "石家庄": ["SJW"],
    "呼和浩特": ["HET"],
    "沈阳": ["SHE"],
    "大连": ["DLC"],
    "长春": ["CGQ"],
    "哈尔滨": ["HRB"],
    "东京": ["NRT", "HND"],
    "大阪": ["KIX"],
    "首尔": ["ICN", "GMP"],
    "新加坡": ["SIN"],
    "曼谷": ["BKK", "DMK"],
    "吉隆坡": ["KUL"],
    "伦敦": ["LHR", "LGW"],
    "巴黎": ["CDG", "ORY"],
    "纽约": ["JFK", "EWR"],
    "洛杉矶": ["LAX"],
    "旧金山": ["SFO"],
    "悉尼": ["SYD"],
    "墨尔本": ["MEL"],
    "温哥华": ["YVR"],
    "多伦多": ["YYZ"],
    "迪拜": ["DXB"],
    "多哈": ["DOH"],
    "莫斯科": ["SVO", "DME"],
    "法兰克福": ["FRA"],
    "阿姆斯特丹": ["AMS"],
    "罗马": ["FCO"],
    "马德里": ["MAD"],
}


def _valid_tz(name: str | None) -> str:
    text = str(name or "").strip()
    if not text or len(text) > 64:
        return ""
    try:
        ZoneInfo(text)
    except Exception:  # noqa: BLE001 - 缺失 tzdata/非法时区名时回退固定偏移
        return ""
    return text


class AirportDirectory:
    """机场目录（IATA/ICAO 查询、搜索、最近机场、城市映射、时区换算）。"""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        payload: dict | None = None,
    ) -> None:
        self._path = Path(path) if path else DEFAULT_DATA_PATH
        self._payload = payload
        self._loaded = False
        self._meta: dict = {}
        self._airports: list[dict] = []
        self._by_iata: dict[str, dict] = {}
        self._by_icao: dict[str, dict] = {}
        self._city_sorted = sorted(CITY_IATA, key=len, reverse=True)

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        data = self._payload
        if data is None:
            try:
                data = json.loads(self._path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                logger.warning("加载离线机场数据失败（已降级为空目录）: %s", exc)
                data = {}
        if not isinstance(data, dict):
            data = {}
        self._meta = dict(data.get("meta") or {})
        rows = data.get("airports") or []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            try:
                lat = float(row.get("lat"))
                lon = float(row.get("lon"))
            except (TypeError, ValueError):
                continue
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                continue
            record = {
                "iata": str(row.get("iata") or "").strip().upper()[:3],
                "icao": str(row.get("icao") or "").strip().upper()[:4],
                "name": str(row.get("name") or "")[:120],
                "city": str(row.get("city") or "")[:80],
                "country": str(row.get("country") or "").strip().upper()[:2],
                "lat": lat,
                "lon": lon,
                "tz": str(row.get("tz") or "")[:64],
                "tz_offset": row.get("tz_offset"),
                "scheduled": bool(row.get("scheduled", True)),
            }
            if not record["iata"] and not record["icao"]:
                continue
            self._airports.append(record)
            if record["iata"] and record["iata"] not in self._by_iata:
                self._by_iata[record["iata"]] = record
            if record["icao"] and record["icao"] not in self._by_icao:
                self._by_icao[record["icao"]] = record

    def describe(self) -> dict:
        self._ensure_loaded()
        return {
            "count": len(self._airports),
            "generated": self._meta.get("generated"),
            "sources": list(self._meta.get("sources") or []),
        }

    def lookup(self, code: str | None) -> dict | None:
        """按 IATA 或 ICAO 查机场。"""
        self._ensure_loaded()
        text = str(code or "").strip().upper()
        if not text:
            return None
        return self._by_iata.get(text) or self._by_icao.get(text)

    def search(self, query: str | None, limit: int = 10) -> list[dict]:
        """按 IATA/ICAO/城市/机场名搜索，代码精确匹配优先。"""
        self._ensure_loaded()
        text = str(query or "").strip().lower()
        if not text:
            return []
        limit = max(1, min(int(limit or 10), 50))
        ranked: list[tuple[int, dict]] = []
        for item in self._airports:
            iata = item["iata"].lower()
            icao = item["icao"].lower()
            city = item["city"].lower()
            name = item["name"].lower()
            if text in {iata, icao}:
                rank = 0
            elif iata.startswith(text) or icao.startswith(text):
                rank = 1
            elif city.startswith(text):
                rank = 2
            elif name.startswith(text):
                rank = 3
            elif text in city or text in name:
                rank = 4
            else:
                continue
            ranked.append((rank, item))
            if len(ranked) > limit * 8:
                break
        ranked.sort(key=lambda pair: (pair[0], not pair[1]["scheduled"], pair[1]["iata"]))
        return [dict(item) for _, item in ranked[:limit]]

    def airports_for_city(self, city: str | None) -> list[dict]:
        """城市名（支持「成都天府」这类后缀）→ 已收录机场列表。"""
        self._ensure_loaded()
        text = str(city or "").strip()
        if not text:
            return []
        codes: list[str] | None = CITY_IATA.get(text)
        if codes is None:
            for city_name in self._city_sorted:
                if text.startswith(city_name):
                    codes = CITY_IATA[city_name]
                    break
        result: list[dict] = []
        for code in codes or []:
            item = self.lookup(code)
            if item and item not in result:
                result.append(item)
        return result

    def airport_for_city(self, city: str | None) -> dict | None:
        items = self.airports_for_city(city)
        return items[0] if items else None

    def resolve(self, city_or_code: str | None) -> dict | None:
        """先按 IATA/ICAO，再按中文城市名解析机场。"""
        return self.lookup(city_or_code) or self.airport_for_city(city_or_code)

    def nearest(
        self, lat: float, lon: float, *, limit: int = 5, scheduled_only: bool = True
    ) -> list[dict]:
        """按球面距离返回附近机场（附带 distance_km）。"""
        self._ensure_loaded()
        limit = max(1, min(int(limit or 5), 20))
        scored: list[tuple[float, dict]] = []
        point = (float(lat), float(lon))
        for item in self._airports:
            if scheduled_only and not item.get("scheduled"):
                continue
            try:
                dist = great_circle_km(point, (item["lat"], item["lon"]))
            except (TypeError, ValueError):
                continue
            scored.append((dist, item))
        scored.sort(key=lambda pair: pair[0])
        result = []
        for dist, item in scored[:limit]:
            record = dict(item)
            record["distance_km"] = round(dist, 1)
            result.append(record)
        return result

    def timezone_for(self, city_or_code: str | None) -> str:
        """返回可用于 ZoneInfo 的时区名（缺失时返回空串）。"""
        airport = self.resolve(city_or_code)
        if not airport:
            return ""
        return _valid_tz(airport.get("tz"))

    def local_time(self, city_or_code: str | None, *, now: datetime | None = None) -> dict | None:
        """机场/城市当前本地时间（优先 IANA 时区，Windows 无 tzdata 时回退固定偏移）。"""
        airport = self.resolve(city_or_code)
        if not airport:
            return None
        tz_name = _valid_tz(airport.get("tz"))
        base = now or now_utc()
        if base.tzinfo is None:
            base = base.replace(tzinfo=dt_timezone.utc)
        zone = None
        if tz_name:
            try:
                zone = ZoneInfo(tz_name)
            except Exception:  # noqa: BLE001
                zone = None
        if zone is None:
            offset = airport.get("tz_offset")
            if offset is not None:
                try:
                    zone = dt_timezone(timedelta(hours=float(offset)))
                except (TypeError, ValueError):
                    zone = None
        if zone is None:
            return None
        local = base.astimezone(zone)
        offset_hours = local.utcoffset().total_seconds() / 3600 if local.utcoffset() else 0.0
        return {
            "airport": airport["iata"] or airport["icao"],
            "tz": tz_name or f"UTC{offset_hours:+g}",
            "local_time": local.strftime("%Y-%m-%d %H:%M"),
            "utc_offset_hours": offset_hours,
        }


__all__ = ["AirportDirectory", "CITY_IATA", "DEFAULT_DATA_PATH"]
