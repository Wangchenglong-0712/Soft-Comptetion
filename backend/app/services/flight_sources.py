"""??????????FlyAI CLI ????? HTTP ?????????

? real_flight.py ??????????????/??????RealFlightPoller ???????
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.services.fare_rules import FARE_TIERS, infer_fare_tier
from app.services.flight_fees import FlightFeeRule, compute_flight_fees

logger = logging.getLogger(__name__)

def _to_int(value) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def segment_dep_time(seg: dict) -> str:
    """兼容不同字段名的起飞时间（FlyAI 不同版本可能返回 departDateTime/segDepartTime）。"""
    return str(seg.get("departDateTime") or seg.get("departTime") or "")


def _to_bool(value) -> bool | None:
    if isinstance(value, bool):
        return value
    if value is None:
        return None
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "y", "是", "可", "允许"):
        return True
    if text in ("false", "0", "no", "n", "否", "不可", "不允许"):
        return False
    return None


def _parse_baggage_kg(value) -> int | None:
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return max(0, int(value))
    text = str(value).strip().lower()
    if not text:
        return None
    if text in ("无", "none", "no", "0", "0kg"):
        return 0
    digits = "".join(ch for ch in text if ch.isdigit())
    if digits:
        return int(digits)
    return None


class FlyAISource:
    """飞猪 FlyAI CLI 封装：search-flight → 结构化航班列表（price = 含税估算价，另附票面价与税费明细）。"""

    name = "flyai"

    def __init__(
        self,
        cli_path: str,
        *,
        timeout_seconds: float = 45.0,
        retries: int = 1,
        fee_rule: FlightFeeRule | None = None,
        parse_failure_alert_threshold: int = 3,
        on_parse_failure: Callable[[int, str], None] | None = None,
    ) -> None:
        self._cli = cli_path
        self._timeout = timeout_seconds
        self._retries = max(0, retries)
        self._fee_rule = fee_rule or FlightFeeRule()
        self._parse_failure_alert_threshold = max(1, int(parse_failure_alert_threshold))
        self._on_parse_failure = on_parse_failure
        # 可观测指标：解析失败计数（无效 JSON / 输出结构异常），供 /metrics 与探活脚本发现上游改版
        self.parse_failures = 0
        self.consecutive_parse_failures = 0
        self.last_parse_failure_reason: str | None = None
        self.last_cli_failure_reason: str | None = None

    def availability(self) -> dict:
        """返回主数据源是否真实可用；不能只看 poller 对象是否创建。"""
        cli = str(self._cli or "").strip()
        exists = bool(cli) and (
            os.path.isfile(cli)
            or (shutil.which(cli) is not None)
            or shutil.which(os.path.basename(cli)) is not None
        )
        return {
            "name": self.name,
            "ready": exists,
            "reason": None if exists else "flyai_cli_missing",
            "detail": None if exists else f"未找到 FlyAI CLI 可执行文件：{cli or '(未配置)'}",
        }

    def _record_parse_failure(self, reason: str) -> None:
        self.parse_failures += 1
        self.consecutive_parse_failures += 1
        self.last_parse_failure_reason = reason
        logger.warning("FlyAI 输出解析失败（%s），忽略本轮", reason)
        if (
            self._on_parse_failure is not None
            and self.consecutive_parse_failures == self._parse_failure_alert_threshold
        ):
            try:
                self._on_parse_failure(self.consecutive_parse_failures, reason)
            except Exception:  # noqa: BLE001  # 告警回调失败不影响解析主链路
                logger.exception("FlyAI 解析失败告警回调异常（忽略）")

    @staticmethod
    def _extract_json_object(text: str) -> Any:
        """容忍 CLI 在 JSON 前后输出提示/日志：优先整体解析，失败则截取首个 { 到最后一个 }。"""
        cleaned = str(text or "").lstrip("\ufeff").strip()
        try:
            return json.loads(cleaned)
        except (json.JSONDecodeError, ValueError):
            start, end = cleaned.find("{"), cleaned.rfind("}")
            if start >= 0 and end > start:
                return json.loads(cleaned[start : end + 1])
            raise

    def search_flights(self, origin: str, dest: str, date: str) -> list[dict] | None:
        """返回航班列表；失败重试一次，仍失败返回 None（调用方跳过本轮）。"""
        proc = None
        for attempt in range(self._retries + 1):
            proc = self._run_cli(origin, dest, date)
            if proc is not None:
                break
            if attempt < self._retries:
                time.sleep(1.0)
        if proc is None:
            return None
        try:
            data = self._extract_json_object(proc.stdout)
        except (json.JSONDecodeError, ValueError):
            self._record_parse_failure("invalid_json")
            return None
        if not isinstance(data, dict):
            self._record_parse_failure("non_object_json")
            return None
        nested = data.get("data")
        if nested is None:
            items: Any = []
        elif isinstance(nested, dict):
            items = nested.get("itemList") or []
        else:
            self._record_parse_failure("data_not_object")
            return None
        if not isinstance(items, list):
            self._record_parse_failure("item_list_not_list")
            return None
        flights: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            parsed = self._parse_item(item, date, self._fee_rule)
            if parsed:
                flights.append(parsed)
        self.consecutive_parse_failures = 0
        return flights

    def _run_cli(self, origin: str, dest: str, date: str) -> subprocess.CompletedProcess | None:
        """执行一次 FlyAI CLI；超时/退出码非 0 返回 None。"""
        try:
            proc = subprocess.run(  # noqa: S603
                [
                    self._cli,
                    "search-flight",
                    "--origin", origin,
                    "--destination", dest,
                    "--dep-date", date,
                ],
                capture_output=True,
                timeout=self._timeout,
                encoding="utf-8",
                errors="replace",
            )
        except (subprocess.SubprocessError, OSError) as exc:
            self.last_cli_failure_reason = str(exc)[:200]
            logger.warning("FlyAI CLI 调用失败: %s", exc)
            return None
        if proc.returncode != 0:
            self.last_cli_failure_reason = (
                f"exit_code={proc.returncode}: {(proc.stderr or '')[:160]}"
            )
            logger.warning("FlyAI CLI 退出码 %s: %s", proc.returncode, (proc.stderr or "")[:200])
            return None
        self.last_cli_failure_reason = None
        return proc

    @staticmethod
    def _parse_item(
        item: dict, fallback_date: str, fee_rule: FlightFeeRule | None = None
    ) -> dict | None:
        journeys = item.get("journeys") or []
        segments = (journeys[0].get("segments") or []) if journeys else []
        if not segments:
            return None
        seg = segments[0]
        last_seg = segments[-1]
        ticket_price = _to_int(item.get("ticketPrice"))
        if ticket_price is None or ticket_price <= 0:
            return None
        # 含税估算：FlyAI 只返回票面价；按航段累加机场建设费与燃油附加费（中转每段各计一次）
        baggage_raw = (
            item.get("baggageWeight")
            or item.get("baggage")
            or seg.get("baggage")
            or seg.get("freeBaggage")
        )
        baggage_kg = _parse_baggage_kg(baggage_raw)
        refundable = _to_bool(
            item.get("refundable", seg.get("refundable", item.get("canRefund")))
        )
        changeable = _to_bool(
            item.get("changeable", seg.get("changeable", item.get("canChange")))
        )
        fare_basis = str(
            item.get("fareBasis")
            or item.get("fareBasisCode")
            or item.get("fareClass")
            or seg.get("fareBasis")
            or seg.get("fareClass")
            or ""
        ).strip().upper()
        fare_tier_raw = str(item.get("fareTier") or seg.get("fareTier") or "").strip().lower()
        fare_tier = (
            fare_tier_raw
            if fare_tier_raw in FARE_TIERS
            else infer_fare_tier(
                {
                    "cabin_class": str(seg.get("seatClassName") or ""),
                    "fare_basis": fare_basis,
                    "refundable": refundable,
                    "changeable": changeable,
                }
            )
        )
        fee_segments = [
            (
                s.get("depCityName") or s.get("depStationName"),
                s.get("arrCityName") or s.get("arrStationName"),
            )
            for s in segments
        ]
        rule = fee_rule or FlightFeeRule()
        fees = compute_flight_fees(ticket_price, fee_segments, rule)
        dep_dt = str(seg.get("depDateTime") or segment_dep_time(seg) or "")
        duration_min = _to_int(journeys[0].get("totalDuration")) or 0
        arr_dt_text = str(last_seg.get("arrDateTime") or last_seg.get("arrivalDateTime") or "")
        arr_time = arr_dt_text[11:16] if len(arr_dt_text) >= 16 else ""
        if not arr_time and dep_dt and duration_min:
            try:
                arr_time = (
                    datetime.strptime(dep_dt[:19], "%Y-%m-%d %H:%M:%S")
                    + timedelta(minutes=duration_min)
                ).strftime("%H:%M")
            except ValueError:
                arr_time = ""
        layover_min: int | None = None
        if len(segments) > 1:
            gaps: list[int] = []
            for prev, nxt in zip(segments, segments[1:]):
                prev_arr = str(prev.get("arrDateTime") or "")
                next_dep = str(nxt.get("depDateTime") or "")
                try:
                    gaps.append(
                        int(
                            (
                                datetime.fromisoformat(next_dep[:19])
                                - datetime.fromisoformat(prev_arr[:19])
                            ).total_seconds()
                            // 60
                        )
                    )
                except ValueError:
                    gaps = []
                    break
            if gaps:
                layover_min = max(0, sum(gaps))
        breakdown = rule.include_fees
        return {
            "flight_no": str(seg.get("marketingTransportNo") or ""),
            "airline": str(seg.get("marketingTransportName") or "").replace("|", "/"),
            "journey_type": str(journeys[0].get("journeyType") or ""),
            "depart_time": dep_dt[11:16] if len(dep_dt) >= 16 else "",
            "arr_time": arr_time,
            "date": dep_dt[:10] or fallback_date,
            # price = 用于预算比较/提醒/落库的最终口径：默认含税估算价（ticket_price + 两项费用）
            "price": fees.final_price,
            "ticket_price": fees.ticket_price if breakdown else None,
            "airport_fee": fees.airport_fee if breakdown else None,
            "fuel_surcharge": fees.fuel_surcharge if breakdown else None,
            "tax": fees.tax if breakdown else None,
            "fare_source": "local_rule" if breakdown else None,
            "fare_verified": False if breakdown else None,
            "seats": _to_int(seg.get("quantity")) or 0,
            "cabin_class": str(seg.get("seatClassName") or ""),
            "duration_min": duration_min,
            "stops": max(0, len(segments) - 1),
            "layover_min": layover_min,
            "baggage_kg": baggage_kg,
            "refundable": refundable,
            "changeable": changeable,
            "fare_basis": fare_basis or None,
            "fare_tier": fare_tier,
            "dep_airport": str(
                seg.get("depStationName") or seg.get("depAirportName") or ""
            ),
            "arr_airport": str(
                last_seg.get("arrStationName") or last_seg.get("arrAirportName") or ""
            ),
            "segments": [
                {
                    "flight_no": str(s.get("marketingTransportNo") or ""),
                    "dep_airport": str(s.get("depStationName") or s.get("depCityName") or ""),
                    "arr_airport": str(s.get("arrStationName") or s.get("arrCityName") or ""),
                    "dep_time": str(s.get("depDateTime") or "")[11:16],
                    "arr_time": str(
                        s.get("arrDateTime") or s.get("arrivalDateTime") or ""
                    )[11:16],
                }
                for s in segments
            ],
            "booking_url": str(item.get("jumpUrl") or ""),
        }


class HttpFlightSource:
    """通用 HTTP JSON 第二数据源适配器（可插拔；主源 FlyAI 失败时由 Failover 切换）。

    契约：GET {url}?origin=福州&destination=成都&date=2027-02-14
    - 可选 Authorization: Bearer {token}
    - 响应 JSON 支持 {"flights": [...]} 或 {"data": {"flights": [...]}}
    - 每个航班字段（兼容驼峰/下划线）：
      flight_no, airline, journey_type/journeyType 或 direct(bool),
      depart_time/departTime, date, ticket_price/ticketPrice 或 price,
      seats/quantity, cabin_class/cabinClass, duration_min,
      dep_airport, arr_airport, booking_url/jumpUrl
    价格口径与 FlyAI 保持一致：若提供 ticket_price 则按 FlightFeeRule 计算含税估算价；
    若只提供 price 则视为已含税最终价（ticket_price 置空）。
    """

    def __init__(
        self,
        name: str,
        url: str,
        *,
        token: str | None = None,
        timeout_seconds: float = 8.0,
        fee_rule: FlightFeeRule | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        self.name = name or "secondary"
        self._url = url
        self._token = token
        self._fee_rule = fee_rule or FlightFeeRule()
        self._http = http or httpx.Client(timeout=timeout_seconds)
        self.parse_failures = 0

    def availability(self) -> dict:
        ready = bool(str(self._url or "").strip())
        return {
            "name": self.name,
            "ready": ready,
            "reason": None if ready else "secondary_url_missing",
            "detail": None if ready else "未配置第二真实源 URL",
        }

    @staticmethod
    def _first(data: dict, *keys: str):
        for key in keys:
            if key in data and data[key] is not None:
                return data[key]
        return None

    def _parse_flight(self, item: dict, fallback_date: str) -> dict | None:
        if not isinstance(item, dict):
            return None
        flight_no = str(self._first(item, "flight_no", "flightNo") or "").strip()
        if not flight_no:
            return None
        raw_time = str(self._first(item, "depart_time", "departTime") or "").strip()
        depart_time = raw_time[11:16] if len(raw_time) >= 16 else raw_time[:5]
        date_value = str(self._first(item, "date", "depDate") or (raw_time[:10] if raw_time else "") or fallback_date)
        direct = self._first(item, "direct")
        journey_raw = self._first(item, "journey_type", "journeyType")
        if journey_raw:
            journey_type = "直达" if str(journey_raw) in ("直达", "direct", "直飞") else str(journey_raw)
        elif direct is not None:
            journey_type = "直达" if bool(direct) else "中转"
        else:
            journey_type = ""
        seats = _to_int(self._first(item, "seats", "quantity")) or 0
        cabin = str(self._first(item, "cabin_class", "cabinClass") or "")
        ticket_price = _to_int(self._first(item, "ticket_price", "ticketPrice"))
        final_price = _to_int(self._first(item, "price", "final_price", "finalPrice"))
        if ticket_price is None and final_price is None:
            return None
        origin = str(self._first(item, "dep_airport", "depCityName", "origin") or "")
        dest = str(self._first(item, "arr_airport", "arrCityName", "destination") or "")
        if ticket_price is not None and ticket_price > 0:
            fees = compute_flight_fees(ticket_price, [(origin, dest)], self._fee_rule)
            price = fees.final_price
            breakdown = self._fee_rule.include_fees
            ticket_out = fees.ticket_price if breakdown else None
            airport_fee = fees.airport_fee if breakdown else None
            fuel = fees.fuel_surcharge if breakdown else None
            tax_out = fees.tax if breakdown else None
            fare_source = "local_rule" if breakdown else None
            fare_verified = False if breakdown else None
        else:
            price = int(final_price or 0)
            ticket_out = airport_fee = fuel = tax_out = None
            fare_source = "provider_final" if price > 0 else None
            fare_verified = True if price > 0 else None
        if price <= 0:
            return None
        refundable = _to_bool(
            self._first(item, "refundable", "canRefund", "isRefundable", "refund")
        )
        changeable = _to_bool(
            self._first(item, "changeable", "canChange", "isChangeable", "change")
        )
        baggage_kg = _parse_baggage_kg(
            self._first(
                item,
                "baggage_kg",
                "baggageKg",
                "free_baggage_kg",
                "freeBaggageKg",
                "baggageWeight",
                "baggage",
            )
        )
        fare_basis = str(
            self._first(item, "fare_basis", "fareBasis", "fare_class", "fareClass") or ""
        ).strip().upper()
        fare_tier_raw = str(self._first(item, "fare_tier", "fareTier") or "").strip().lower()
        fare_tier = (
            fare_tier_raw
            if fare_tier_raw in FARE_TIERS
            else infer_fare_tier(
                {
                    "cabin_class": cabin,
                    "fare_basis": fare_basis,
                    "refundable": refundable,
                    "changeable": changeable,
                }
            )
        )
        duration_min = _to_int(self._first(item, "duration_min", "duration", "totalDuration")) or 0
        stops_raw = self._first(item, "stops", "stop_count")
        if stops_raw is None:
            stops = 0 if journey_type == "直达" else None
        else:
            stops = max(0, _to_int(stops_raw) or 0)
        arr_time_raw = str(self._first(item, "arr_time", "arrival_time", "arrTime") or "")
        arr_time = arr_time_raw[11:16] if len(arr_time_raw) >= 16 else arr_time_raw[:5]
        if not arr_time and depart_time and duration_min:
            try:
                arr_time = (
                    datetime.strptime(f"2000-01-01 {depart_time}", "%Y-%m-%d %H:%M")
                    + timedelta(minutes=duration_min)
                ).strftime("%H:%M")
            except ValueError:
                arr_time = ""
        return {
            "flight_no": flight_no,
            "airline": str(self._first(item, "airline", "marketingTransportName") or "").replace("|", "/"),
            "journey_type": journey_type,
            "depart_time": depart_time,
            "arr_time": arr_time,
            "date": date_value,
            "price": price,
            "ticket_price": ticket_out,
            "airport_fee": airport_fee,
            "fuel_surcharge": fuel,
            "tax": tax_out,
            "fare_source": fare_source,
            "fare_verified": fare_verified,
            "seats": seats,
            "cabin_class": cabin,
            "duration_min": duration_min,
            "stops": stops,
            "layover_min": _to_int(self._first(item, "layover_min", "layoverMin")),
            "baggage_kg": baggage_kg,
            "refundable": refundable,
            "changeable": changeable,
            "fare_basis": fare_basis or None,
            "fare_tier": fare_tier,
            "dep_airport": origin,
            "arr_airport": dest,
            "booking_url": str(self._first(item, "booking_url", "bookingUrl", "jumpUrl") or ""),
        }

    def search_flights(self, origin: str, dest: str, date: str) -> list[dict] | None:
        headers = {"Accept": "application/json"}
        if self._token:
            headers["Authorization"] = f"Bearer {self._token}"
        try:
            response = self._http.get(
                self._url,
                params={"origin": origin, "destination": dest, "date": date},
                headers=headers,
            )
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            if isinstance(exc, ValueError):
                self.parse_failures += 1
            logger.warning("第二数据源 %s 查询失败（%s→%s %s）: %s", self.name, origin, dest, date, exc)
            return None
        if not isinstance(data, dict):
            self.parse_failures += 1
            return None
        raw_items = data.get("flights")
        if raw_items is None:
            inner = data.get("data")
            if isinstance(inner, dict):
                raw_items = inner.get("flights") or inner.get("itemList")
            elif isinstance(inner, list):
                raw_items = inner
        if raw_items is None:
            return []
        if not isinstance(raw_items, list):
            self.parse_failures += 1
            return None
        flights = []
        for item in raw_items:
            parsed = self._parse_flight(item, date)
            if parsed:
                flights.append(parsed)
        return flights


class FailoverFlightSource:
    """按顺序尝试多个真实数据源：主源失败/异常时自动切到下一个；全部失败返回 None。"""

    def __init__(self, sources: list) -> None:
        self._sources = [source for source in sources if source is not None]
        if not self._sources:
            raise ValueError("FailoverFlightSource 至少需要一个数据源")
        self.name = "+".join(str(getattr(source, "name", "source")) for source in self._sources)
        self._lock = threading.Lock()
        self.fallback_count = 0
        self.last_source: str | None = None

    @property
    def sources(self) -> list:
        return list(self._sources)

    @property
    def parse_failures(self) -> int:
        return sum(int(getattr(source, "parse_failures", 0) or 0) for source in self._sources)

    def stats(self) -> dict:
        with self._lock:
            return {
                "sources": [str(getattr(source, "name", "source")) for source in self._sources],
                "fallback_count": self.fallback_count,
                "last_source": self.last_source,
            }

    def availability(self) -> dict:
        details = []
        for source in self._sources:
            fn = getattr(source, "availability", None)
            if callable(fn):
                details.append(fn())
            else:
                details.append(
                    {"name": getattr(source, "name", "source"), "ready": True, "reason": None, "detail": None}
                )
        ready = any(item.get("ready") for item in details)
        reasons = [str(item.get("reason")) for item in details if not item.get("ready") and item.get("reason")]
        return {
            "name": self.name,
            "ready": ready,
            "reason": None if ready else (reasons[0] if reasons else "flight_source_unavailable"),
            "detail": None if ready else "；".join(
                str(item.get("detail") or item.get("name") or "") for item in details if not item.get("ready")
            ),
            "sources": details,
        }

    def search_flights(self, origin: str, dest: str, date: str) -> list[dict] | None:
        for index, source in enumerate(self._sources):
            try:
                flights = source.search_flights(origin, dest, date)
            except Exception:  # noqa: BLE001  # 单数据源异常继续尝试下一个
                logger.warning(
                    "数据源 %s 查询异常，尝试下一个: %s→%s %s",
                    getattr(source, "name", source),
                    origin,
                    dest,
                    date,
                    exc_info=True,
                )
                flights = None
            if flights is not None:
                with self._lock:
                    self.last_source = str(getattr(source, "name", "source"))
                    if index > 0:
                        self.fallback_count += 1
                return flights
        return None


