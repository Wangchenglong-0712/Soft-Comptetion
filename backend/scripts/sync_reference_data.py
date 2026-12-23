"""同步免 Key 公开参考数据：OurAirports + OpenFlights → app/data/airports.json。

用法（backend/ 目录，无新增依赖，仅标准库）：
    python -X utf8 scripts/sync_reference_data.py
    python -X utf8 scripts/sync_reference_data.py --offline --output app/data/airports.json

说明：
- OurAirports（Public Domain）提供较新的机场名称/城市/坐标/IATA/ICAO；
- OpenFlights（ODbL，需署名）提供 IANA 时区名与时区偏移；
- 生成紧凑 JSON 供运行时离线加载，测试不触网。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import urllib.request
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_OUTPUT = ROOT / "app" / "data" / "airports.json"
OURAIRPORTS_URL = "https://davidmegginson.github.io/ourairports-data/airports.csv"
OPENFLIGHTS_URL = "https://raw.githubusercontent.com/jpatokal/openflights/master/data/airports.dat"
USER_AGENT = "WingWatch-reference-sync/1.0"


def fetch_text(url: str, timeout: float = 30.0) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - 固定公开 HTTPS 源
        return response.read().decode("utf-8-sig", errors="replace")


def parse_ourairports(text: str) -> list[dict]:
    airports: list[dict] = []
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        iata = (row.get("iata_code") or "").strip().upper()
        icao = (row.get("gps_code") or row.get("ident") or "").strip().upper()
        kind = (row.get("type") or "").strip()
        if not iata or kind not in {"large_airport", "medium_airport", "small_airport"}:
            continue
        try:
            lat = round(float(row.get("latitude_deg") or 0), 4)
            lon = round(float(row.get("longitude_deg") or 0), 4)
        except ValueError:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            continue
        airports.append(
            {
                "iata": iata,
                "icao": icao,
                "name": (row.get("name") or "").strip()[:120],
                "city": (row.get("municipality") or "").strip()[:80],
                "country": (row.get("iso_country") or "").strip().upper()[:2],
                "lat": lat,
                "lon": lon,
                "tz": "",
                "tz_offset": None,
                "scheduled": (row.get("scheduled_service") or "").strip().lower() == "yes",
            }
        )
    return airports


def parse_openflights(text: str) -> list[dict]:
    airports: list[dict] = []
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        if len(row) < 12:
            continue
        if row[4] in {"\\N", ""} and row[5] in {"\\N", ""}:
            continue
        try:
            lat = round(float(row[6]), 4)
            lon = round(float(row[7]), 4)
        except ValueError:
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180) or (lat == 0 and lon == 0):
            continue
        try:
            tz_offset = float(row[9]) if row[9] not in {"\\N", ""} else None
        except ValueError:
            tz_offset = None
        tz = "" if row[11] in {"\\N", ""} else row[11].strip()[:64]
        iata = "" if row[4] in {"\\N", ""} else row[4].strip().upper()[:3]
        icao = "" if row[5] in {"\\N", ""} else row[5].strip().upper()[:4]
        if not iata and not icao:
            continue
        airports.append(
            {
                "iata": iata,
                "icao": icao,
                "name": row[1].strip()[:120],
                "city": row[2].strip()[:80],
                "country": row[3].strip()[:2].upper(),
                "lat": lat,
                "lon": lon,
                "tz": tz,
                "tz_offset": tz_offset,
                "scheduled": True,
            }
        )
    return airports


def merge_airports(ourairports: list[dict], openflights: list[dict]) -> list[dict]:
    by_iata: dict[str, dict] = {}
    open_by_iata = {item["iata"]: item for item in openflights if item.get("iata")}
    open_by_icao = {item["icao"]: item for item in openflights if item.get("icao")}
    for item in ourairports:
        record = dict(item)
        extra = open_by_iata.get(record["iata"]) or open_by_icao.get(record["icao"])
        if extra:
            record["tz"] = extra.get("tz") or ""
            record["tz_offset"] = extra.get("tz_offset")
            if not record.get("city") and extra.get("city"):
                record["city"] = extra["city"]
        by_iata[record["iata"]] = record
    for item in openflights:
        iata = item.get("iata")
        if iata and iata not in by_iata:
            record = dict(item)
            record["scheduled"] = bool(record.get("scheduled"))
            by_iata[iata] = record
    merged = sorted(
        by_iata.values(),
        key=lambda item: (not item.get("scheduled"), item["iata"]),
    )
    # 去重：同 IATA 只保留一条；没有 IATA 但常见 ICAO 不进入按 IATA 索引（保证查找确定性）
    return merged


def build_payload(ourairports_text: str, openflights_text: str) -> dict:
    merged = merge_airports(parse_ourairports(ourairports_text), parse_openflights(openflights_text))
    return {
        "meta": {
            "generated": date.today().isoformat(),
            "count": len(merged),
            "sources": [
                {
                    "name": "OurAirports",
                    "url": OURAIRPORTS_URL,
                    "license": "Public Domain",
                },
                {
                    "name": "OpenFlights",
                    "url": OPENFLIGHTS_URL,
                    "license": "Open Database License (ODbL) - attribution required",
                },
            ],
        },
        "airports": merged,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Sync public airport reference data (no API key)")
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--ourairports-file", default="", help="可选：本地 OurAirports CSV 文件路径")
    parser.add_argument("--openflights-file", default="", help="可选：本地 OpenFlights airports.dat 路径")
    args = parser.parse_args(argv)
    ourairports_text = (
        Path(args.ourairports_file).read_text(encoding="utf-8-sig", errors="replace")
        if args.ourairports_file
        else fetch_text(OURAIRPORTS_URL)
    )
    openflights_text = (
        Path(args.openflights_file).read_text(encoding="utf-8-sig", errors="replace")
        if args.openflights_file
        else fetch_text(OPENFLIGHTS_URL)
    )
    payload = build_payload(ourairports_text, openflights_text)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"reference data synced: {payload['meta']['count']} airports -> {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
