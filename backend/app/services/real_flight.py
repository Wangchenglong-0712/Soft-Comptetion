"""真实机票盯票：飞猪 FlyAI CLI 数据源 + 巡检事件（垂类纵深版）。

能力：
- 按委托单的航线/日期（单日或日期窗口）/往返两程 查询实时票价；
- 按委托单偏好过滤：只直飞、舱等、航司、起飞时段、指定航班号；
- 含税价格：FlyAI 只返回票面价，解析时按国内航线标准累加机场建设费与燃油附加费（flight_fees.py），
  ``price`` 统一为含税估算价（预算比较/防重/落库/决策卡同口径），另附票面价与税费明细；
- 价格记忆：每次巡检存快照（同航线同日最低有座价，含税口径），决策卡可写“比上次通知便宜/近 7 天最低”；
- 巡检日志：每查一条航线留痕（几班直达、最低价、命中几单）；
- 防重持久化在委托单上（last_notified_price/leg），重启后同价不再重复推。

任何失败一律静默降级，绝不影响主链路。
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FuturesTimeoutError, as_completed
from contextlib import contextmanager
from datetime import date as date_cls
from datetime import datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    MonitorEvent,
    OrderPollDiagnostic,
)
from app.services.city_adcode import route_destination_adcode
from app.services.clock import now_utc, shanghai_now, utc_to_local
from app.services.price_history import airline_matches, offer_matches_leg
from app.services.receipt_service import record_receipt
from app.services.trip_legs import (
    all_trip_dates,
    leg_budget,
    leg_definition,
    leg_definitions,
    leg_remaining,
    passenger_counts_from_conditions,
    uses_leg_progress,
)
from app.services.fare_rules import FARE_TIERS, infer_fare_tier
from app.services.flight_fees import (
    PRICE_BASIS_FINAL,
    PRICE_BASIS_TICKET,
    FlightFeeRule,
    compute_flight_fees,
    passenger_fares_from_event,
)
from app.services.source_health import CircuitDecision, SourceHealthTracker

logger = logging.getLogger(__name__)

_TIME_WINDOWS = {"早": (5, 12), "午": (12, 16), "晚": (16, 24), "红眼": (0, 5)}
_CABIN_CN = {"economy": "经济舱", "business": "商务舱", "first": "头等舱"}
_MAX_WINDOW_DAYS = 14


def _to_int(value) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


def _to_minutes(value) -> int | None:
    """'HH:MM' → 当日分钟数；非法返回 None。"""
    text = str(value or "").strip()
    if ":" not in text:
        return None
    try:
        hour, minute = (int(x) for x in text.split(":", 1))
    except (TypeError, ValueError):
        return None
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return hour * 60 + minute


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


class RealFlightPoller:
    """真实盯票循环：轮询飞猪现价 → 预算内降价事件走同一条总线。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        bus,
        source: FlyAISource,
        *,
        health_tracker: SourceHealthTracker | None = None,
        source_name: str = "flyai",
        health_enabled: bool = True,
        price_basis: str = PRICE_BASIS_FINAL,
        scheduler_lock=None,
        lock_ttl_seconds: float = 300.0,
        lock_name: str = "background:real_flight",
        re_alert_cooldown_minutes: int = 180,
        notifier=None,
        health_per_route: bool = True,
        fee_rule: FlightFeeRule | None = None,
        adaptive_polling: bool = False,
        base_interval_seconds: float = 1800.0,
        near_departure_days: int = 3,
        near_departure_interval_seconds: float = 300.0,
        high_priority_interval_seconds: float = 600.0,
        fare_probe: Any = None,
        now_fn=None,
        refresh_wait_seconds: float = 12.0,
        refresh_debounce_seconds: float = 5.0,
        on_refresh_complete=None,
    ) -> None:
        self._session_factory = session_factory
        self._fee_rule = fee_rule or FlightFeeRule()
        self._fare_probe = fare_probe
        self._adaptive_polling = bool(adaptive_polling)
        self._base_interval = max(1.0, float(base_interval_seconds))
        self._near_days = max(1, int(near_departure_days))
        self._near_interval = max(1.0, float(near_departure_interval_seconds))
        self._high_interval = max(1.0, float(high_priority_interval_seconds))
        self._now_fn = now_fn or now_utc
        self._last_polled: dict[int, datetime] = {}
        self._last_skipped_not_due = 0
        self._bus = bus
        self._source = source
        self._source_name = source_name
        self._notifier = notifier
        self._health_per_route = bool(health_per_route)
        self._scheduler_lock = scheduler_lock
        self._lock_ttl_seconds = max(10.0, float(lock_ttl_seconds))
        self._lock_name = lock_name
        self._re_alert_cooldown_seconds = max(0, int(re_alert_cooldown_minutes)) * 60
        # 快照价格口径：final=含税估算价（默认）；ticket=仅票面价（关闭含税开关时与旧数据一致）
        self._price_basis = (
            price_basis if price_basis in (PRICE_BASIS_FINAL, PRICE_BASIS_TICKET) else PRICE_BASIS_FINAL
        )
        # 数据源健康度与熔断：运行时注入共享 tracker；单测未注入时默认装配（同库/内存库）
        if not health_enabled:
            self._health = None
        else:
            self._health = health_tracker or SourceHealthTracker(
                session_factory, source=source_name, base_cooldown_seconds=60.0
            )
        # 可重入互斥锁：后台定时巡检与手动「立即巡检」串行执行，避免并发重复查询/重复写
        self._lock = threading.RLock()
        # 定向单订单刷新：去抖缓存 + 同单并发合并 + 等待上限（超时后后台继续，完成回调推送）
        self._refresh_wait_seconds = max(0.1, float(refresh_wait_seconds))
        self._refresh_debounce_seconds = max(0.0, float(refresh_debounce_seconds))
        self._refresh_lock = threading.Lock()
        self._refresh_inflight: dict[int, Future] = {}
        self._refresh_cache: dict[int, tuple[float, dict]] = {}
        self._on_refresh_complete = on_refresh_complete

    def set_refresh_listener(self, callback) -> None:
        """定向刷新完成回调：callback(order_id, result)（用于 WS 推送结果）。"""
        self._on_refresh_complete = callback

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """与巡检互斥（演示重置/预置时持有，避免巡检结果写回已清空的现场）。"""
        with self._lock:
            yield

    # ---- 巡检主流程 ----

    def poll_once(self, *, force: bool = False) -> dict[str, int]:
        """巡检入口：同一实例上的并发调用（定时 + 手动）会排队串行执行。

        ``force=True`` 忽略自适应调度（用户主动「立即查价」时立即查全部活跃委托）。
        """
        with self._lock:
            if self._scheduler_lock is not None:
                with self._scheduler_lock.hold(
                    self._lock_name, ttl_seconds=self._lock_ttl_seconds
                ) as acquired:
                    if not acquired:
                        return {
                            "queries": 0,
                            "events": 0,
                            "failed": 0,
                            "directs": 0,
                            "skipped_locked": True,
                        }
                    return self._poll_once_locked(force=force)
            return self._poll_once_locked(force=force)

    def force_poll(self) -> dict[str, int]:
        """忽略自适应频率限制，立即巡检全部活跃委托（管理端手动巡检用）。"""
        return self.poll_once(force=True)

    # ---- 定向单订单刷新（去抖 + 同单合并 + 等待上限） ----

    def refresh_order(
        self,
        order_id: int,
        *,
        wait_timeout: float | None = None,
        debounce_seconds: float | None = None,
    ) -> dict:
        """只查询指定委托单涉及的航线/日期。

        - 去抖：同单在 debounce 窗口内再次触发直接复用上次结果（不重复调用上游）；
        - 合并：同单已有查询进行中时等待同一个结果，不重复开线程；
        - 等待上限：等待超过 wait_timeout 返回 pending/accepted，后台继续执行，
          完成后通过 on_refresh_complete 回调（WS 推送）通知用户。
        """
        wait = (
            self._refresh_wait_seconds
            if wait_timeout is None
            else max(0.0, float(wait_timeout))
        )
        debounce = (
            self._refresh_debounce_seconds
            if debounce_seconds is None
            else max(0.0, float(debounce_seconds))
        )
        now_mono = time.monotonic()
        coalesced = False
        with self._refresh_lock:
            cached = self._refresh_cache.get(order_id)
            if debounce > 0 and cached is not None and now_mono - cached[0] <= debounce:
                result = dict(cached[1])
                result["debounced"] = True
                result["order_id"] = order_id
                result["targeted"] = True
                result["pending"] = False
                return result
            future = self._refresh_inflight.get(order_id)
            if future is None or future.done():
                future = Future()
                self._refresh_inflight[order_id] = future
                thread = threading.Thread(
                    target=self._run_order_refresh,
                    args=(order_id, future),
                    daemon=True,
                    name=f"ww-refresh-{order_id}",
                )
                thread.start()
            else:
                coalesced = True
        try:
            result = dict(future.result(timeout=wait))
        except FuturesTimeoutError:
            return {
                "order_id": order_id,
                "targeted": True,
                "status": "accepted",
                "pending": True,
                "queries": 0,
                "events": 0,
                "failed": 0,
                "directs": 0,
                "message": "已在后台定向查价，结果完成后会通过通知推送",
            }
        result["order_id"] = order_id
        result["targeted"] = True
        result["pending"] = False
        if coalesced:
            result["coalesced"] = True
        return result

    def _run_order_refresh(self, order_id: int, future: Future) -> None:
        result: dict
        try:
            if self._scheduler_lock is not None:
                with self._scheduler_lock.hold(
                    self._lock_name, ttl_seconds=self._lock_ttl_seconds
                ) as acquired:
                    if not acquired:
                        result = {
                            "status": "busy",
                            "skipped_locked": True,
                            "queries": 0,
                            "events": 0,
                            "failed": 0,
                            "directs": 0,
                        }
                    else:
                        with self._lock:
                            result = self._poll_once_locked(force=True, order_ids={order_id})
            else:
                with self._lock:
                    result = self._poll_once_locked(force=True, order_ids={order_id})
            result = dict(result)
            result.setdefault("status", "completed")
        except Exception as exc:  # noqa: BLE001  # 定向刷新异常不打断后台线程
            logger.exception("定向查价异常: order=%s", order_id)
            result = {
                "status": "error",
                "error": str(exc)[:200],
                "queries": 0,
                "events": 0,
                "failed": 1,
                "directs": 0,
            }
        result["order_id"] = order_id
        result["targeted"] = True
        with self._refresh_lock:
            self._refresh_cache[order_id] = (time.monotonic(), result)
            if self._refresh_inflight.get(order_id) is future:
                self._refresh_inflight.pop(order_id, None)
        callback = self._on_refresh_complete
        if callback is not None:
            try:
                callback(order_id, result)
            except Exception:  # noqa: BLE001  # 推送失败不影响刷新结果/缓存
                logger.exception("定向刷新结果回调异常（忽略）: order=%s", order_id)
        if not future.done():
            future.set_result(result)

    # ---- 自适应轮询频率（临近出发 / 高优先级 / 待付款更快巡检） ----

    def _days_to_next_trip(self, order, now: datetime) -> int | None:
        today = utc_to_local(now).date()
        upcoming: list[date_cls] = []
        for raw in all_trip_dates(order):
            try:
                day = date_cls.fromisoformat(str(raw)[:10])
            except ValueError:
                continue
            if day >= today:
                upcoming.append(day)
        if not upcoming:
            return None
        return (min(upcoming) - today).days

    def _effective_interval_seconds(
        self, order, now: datetime, base_interval: float | None = None
    ) -> float:
        base = max(1.0, float(base_interval if base_interval is not None else self._base_interval))
        if not self._adaptive_polling:
            return base
        interval = base
        cond = getattr(order, "conditions", None) or {}
        high_priority = str(cond.get("priority") or "").strip().lower() == "high"
        if high_priority or getattr(order, "status", None) is OrderStatus.AWAITING_PAYMENT:
            interval = min(interval, self._high_interval)
        days_left = self._days_to_next_trip(order, now)
        if days_left is not None and days_left <= self._near_days:
            interval = min(interval, self._near_interval)
        return interval

    def _order_due(self, order, now: datetime, *, force: bool) -> bool:
        if force or not self._adaptive_polling:
            return True
        last = self._last_polled.get(order.id)
        if last is None:
            return True
        elapsed = (now - last).total_seconds()
        return elapsed >= self._effective_interval_seconds(order, now)

    def _next_sleep_seconds(self, base_interval: float | None = None) -> float:
        base = max(1.0, float(base_interval if base_interval is not None else self._base_interval))
        if not self._adaptive_polling:
            return base
        now = self._now_fn()
        try:
            with self._session_factory() as session:
                orders = session.scalars(
                    select(DelegationOrder).where(
                        DelegationOrder.status.in_(
                            [OrderStatus.WATCHING, OrderStatus.AWAITING_PAYMENT]
                        ),
                        DelegationOrder.category == OrderCategory.FLIGHT,
                    )
                ).all()
                if not orders:
                    return base
                return min(self._effective_interval_seconds(order, now, base) for order in orders)
        except Exception:  # noqa: BLE001
            logger.exception("计算下次巡检间隔失败（忽略）")
            return base

    def _poll_once_locked(
        self, *, force: bool = False, order_ids: set[int] | None = None
    ) -> dict[str, int]:
        stats = {"queries": 0, "events": 0, "failed": 0, "directs": 0}
        # 定向查询：用户点「立即查真实价」只查本单涉及的航线/日期
        legs = self._watching_legs(force=force, order_ids=order_ids)
        if self._last_skipped_not_due:
            stats["skipped_not_due"] = self._last_skipped_not_due
        if not legs:
            return stats

        # 同一 (航线, 日期) 只查一次
        keys = sorted({(leg["route"], d) for leg in legs for d in leg["dates"]})
        if not keys:
            return stats
        tracker = self._health
        results: dict[tuple[str, str], list[dict] | None] = {}
        latencies: dict[tuple[str, str], float] = {}
        blocked_routes: set[str] = set()
        if tracker is None:
            results, latencies = self._query_all_timed(keys)
        elif not self._health_per_route:
            decision = tracker.allow_request(self._source_name)
            if not decision.allowed:
                # 熔断开启：本轮跳过真实查询（不调用数据源、不写快照/日志、不影响 Mock 注入）
                stats["skipped"] = True
                stats["circuit_state"] = decision.state
                stats["retry_after_seconds"] = round(decision.retry_after_seconds, 1)
                return stats
            if decision.probe:
                # 半开状态：只放行 1 次试探；试探成功恢复 closed 后再查剩余查询
                probe_key = keys[0]
                flights, elapsed = self._timed_query(probe_key)
                results[probe_key] = flights
                latencies[probe_key] = elapsed
                if flights is None or len(flights) == 0:
                    tracker.record_failure(
                        self._source_name,
                        error="FlyAI 试探查询失败/空结果",
                        latency_ms=elapsed,
                    )
                else:
                    tracker.record_success(self._source_name, latency_ms=elapsed)
                if flights is not None and len(keys) > 1:
                    rest_results, rest_latencies = self._query_all_timed(keys[1:])
                    results.update(rest_results)
                    latencies.update(rest_latencies)
                    self._record_outcomes(rest_results, rest_latencies)
            else:
                # 并发查询：窗口/多航线时 N 次串行子进程调用 → 最多 4 路并发（约 1 次耗时）
                results, latencies = self._query_all_timed(keys)
                self._record_outcomes(results, latencies)
        else:
            # 按航线熔断：单条航线失败/空结果只隔离该航线，其他航线照常查询
            routes = sorted({route for route, _ in keys})
            allowed_routes: set[str] = set()
            probe_routes: set[str] = set()
            open_state = "open"
            retry_after = 0.0
            for route in routes:
                route_decision = tracker.allow_request(self._route_source(route))
                if not route_decision.allowed:
                    blocked_routes.add(route)
                    if not blocked_routes or len(blocked_routes) == 1:
                        open_state = route_decision.state
                        retry_after = route_decision.retry_after_seconds
                    continue
                allowed_routes.add(route)
                if route_decision.probe:
                    probe_routes.add(route)
            if not allowed_routes:
                stats["skipped"] = True
                stats["circuit_state"] = open_state
                stats["retry_after_seconds"] = round(float(retry_after), 1)
                stats["skipped_routes"] = len(blocked_routes)
                return stats
            query_keys: list[tuple[str, str]] = []
            for route in routes:
                if route not in allowed_routes:
                    continue
                route_keys = [key for key in keys if key[0] == route]
                if route in probe_routes:
                    query_keys.append(route_keys[0])  # 半开航线只试探首个日期
                else:
                    query_keys.extend(route_keys)
            results, latencies = self._query_all_timed(query_keys)
            for key in sorted(query_keys):
                self._record_outcome(key, results.get(key), latencies.get(key, 0.0))

        health_snapshot = tracker.status(self._source_name) if tracker is not None else None
        health_label = "healthy"
        if (
            any(flights is None or len(flights) == 0 for flights in results.values())
            or blocked_routes
            or (health_snapshot is not None and health_snapshot.get("state") != "closed")
        ):
            health_label = "degraded"

        stats["queries"] = len(results)
        empty_count = 0
        for flights in results.values():
            if flights is None:
                stats["failed"] += 1
                continue
            if len(flights) == 0:
                empty_count += 1
                continue
            stats["directs"] += len(
                [f for f in flights if f["journey_type"] == "直达" and f["flight_no"] and f["seats"] > 0]
            )
        if empty_count:
            stats["empty"] = empty_count
        if blocked_routes:
            stats["skipped_routes"] = len(blocked_routes)

        now = now_utc()
        hist_lows = self._history_lows(keys, now)  # 单条聚合查询（在本轮写入前读历史）
        hist_offers = self._history_offer_rows(keys, now)  # 报价明细（按偏好过滤“近 7 天最低”）

        hits_by_query: dict[tuple[str, str], int] = {}
        # (order_id, price, leg, date, flight_no, notified_at)
        marks: list[tuple[int, int, str | None, str, str, datetime]] = []
        payment_notices = 0
        diagnostics: dict[int, dict] = {}
        for leg in legs:
            order_status = self._status_of(leg["order_id"])
            if leg.get("awaiting_payment"):
                if order_status is OrderStatus.AWAITING_PAYMENT and self._check_payment_offer(
                    leg, results
                ):
                    payment_notices += 1
                continue
            # 同一委托单的多程（往返回程）：前序程已触发时，后续程本轮跳过
            if order_status is not OrderStatus.WATCHING:
                continue
            diag = diagnostics.setdefault(
                leg["order_id"],
                {
                    "route": leg["route"],
                    "dates": list(leg["dates"]),
                    "total_quotes": 0,
                    "eligible": 0,
                    "in_budget": 0,
                    "rejected": {},
                    "candidates": 0,
                    "over_budget": 0,
                    "same_as_last": 0,
                    "failed_queries": 0,
                    "empty_queries": 0,
                },
            )
            eligible: list[dict] = []
            for d in leg["dates"]:
                flights_for_key = results.get((leg["route"], d))
                if flights_for_key is None:
                    diag["failed_queries"] += 1
                    continue
                if not flights_for_key:
                    diag["empty_queries"] += 1
                    continue
                for flight in flights_for_key:
                    diag["total_quotes"] += 1
                    reason = self._ineligible_reason(flight, leg)
                    if reason is not None:
                        rejected_counts = diag["rejected"]
                        rejected_counts[reason] = rejected_counts.get(reason, 0) + 1
                        continue
                    enriched = dict(flight)
                    counts = leg.get("passenger_counts")
                    if counts:
                        breakdown = passenger_fares_from_event(
                            flight,
                            self._fee_rule,
                            adults=counts[0],
                            children=counts[1],
                            infants=counts[2],
                        )
                        enriched["passenger_fares"] = breakdown
                        enriched["_effective_price"] = (
                            int(breakdown["total_price"])
                            if leg.get("budget_scope") == "total"
                            else int(flight["price"])
                        )
                    else:
                        enriched["_effective_price"] = int(flight["price"])
                    eligible.append(enriched)
                    diag["eligible"] += 1
            if not eligible:
                continue
            eligible.sort(key=lambda f: f.get("_effective_price", f["price"]))
            budget = leg.get("budget")
            in_budget_n = sum(
                1
                for f in eligible
                if budget is None
                or int(f.get("_effective_price", f.get("price") or 0)) <= budget
            )
            diag["in_budget"] += in_budget_n
            candidate = self._pick_candidate(eligible, leg, now)
            if candidate is None:
                if in_budget_n == 0:
                    diag["over_budget"] += 1
                else:
                    diag["same_as_last"] += 1
                continue
            if self._fare_probe is not None:
                candidate = self._apply_fare_probe(candidate, leg)
            d = candidate["date"]
            key = (leg["route"], d)
            offer_rows = hist_offers.get(key) or []
            if offer_rows:
                matched_prices = []
                for o in offer_rows:
                    if not offer_matches_leg(o, leg):
                        continue
                    if leg.get("passenger_counts") and leg.get("budget_scope") == "total":
                        scaled = passenger_fares_from_event(
                            {"price": int(o.price)},
                            self._fee_rule,
                            adults=leg["passenger_counts"][0],
                            children=leg["passenger_counts"][1],
                            infants=leg["passenger_counts"][2],
                        )
                        matched_prices.append(int(scaled["total_price"]))
                    else:
                        matched_prices.append(int(o.price))
                hist_low = min(matched_prices) if matched_prices else None
            else:
                hist_low = hist_lows.get(key)  # 旧库无明细时回退快照口径
            trend: dict = {"hist_low": hist_low}
            if leg["last_leg"] == leg["leg"] and leg["last_price"] is not None:
                trend["prev_price"] = leg["last_price"]
            seen_nos = {candidate["flight_no"]}
            competitors: list[dict] = []
            for flight in eligible:
                if flight["flight_no"] in seen_nos:
                    continue
                seen_nos.add(flight["flight_no"])
                competitors.append(flight)
                if len(competitors) == 2:
                    break
            self._emit_price_event(
                leg["route"],
                d,
                candidate,
                competitors,
                leg=leg["leg"],
                trend=trend,
                health_label=health_label,
                passenger_fares=candidate.get("passenger_fares"),
            )
            stats["events"] += 1
            diag["candidates"] += 1
            hits_by_query[(leg["route"], d)] = hits_by_query.get((leg["route"], d), 0) + 1
            # 只在事件真的让该单进入 TRIGGERED（生成了决策卡）时记防重，
            # 避免被别的单抢先触发而白白吃掉本单的通知机会
            if self._status_of(leg["order_id"]) is OrderStatus.TRIGGERED:
                marks.append(
                    (
                        leg["order_id"],
                        int(candidate.get("_effective_price", candidate["price"])),
                        leg["leg"],
                        d,
                        str(candidate["flight_no"]),
                        now,
                    )
                )

        diagnostics_rows: list[OrderPollDiagnostic] = []
        for order_id, diag in diagnostics.items():
            if diag["candidates"] > 0:
                outcome = "candidate"
            elif diag["total_quotes"] == 0 and diag["failed_queries"] > 0:
                outcome = "source_failed"
            elif diag["total_quotes"] == 0:
                outcome = "no_quotes"
            elif diag["eligible"] == 0:
                outcome = "filtered"
            elif diag["in_budget"] == 0:
                outcome = "over_budget"
            elif diag["same_as_last"] > 0:
                outcome = "same_as_last"
            else:
                outcome = "filtered"
            diagnostics_rows.append(
                OrderPollDiagnostic(
                    order_id=order_id,
                    route=str(diag["route"] or "")[:64],
                    query_dates=",".join(str(d) for d in diag["dates"])[:160],
                    total_quotes=int(diag["total_quotes"]),
                    eligible=int(diag["eligible"]),
                    in_budget=int(diag["in_budget"]),
                    outcome=outcome,
                    rejected=dict(diag["rejected"]),
                    created_at=now,
                )
            )
        # 快照 + 巡检日志 + 未命中诊断 + 防重标记 合并为一个写事务（一次提交）
        self._persist_poll(
            results, hits_by_query, marks, now, diagnostics=diagnostics_rows
        )
        if payment_notices:
            stats["payment_notices"] = payment_notices
        return stats

    # ---- 委托单 → 蹲守“程”（单程 / 往返两程 / 日期窗口） ----

    def _watching_legs(
        self, *, force: bool = False, order_ids: set[int] | None = None
    ) -> list[dict]:
        legs: list[dict] = []
        today_iso = shanghai_now().date().isoformat()
        now = self._now_fn()
        skipped_not_due = 0
        with self._session_factory() as session:
            stmt = select(DelegationOrder).where(
                DelegationOrder.status.in_(
                    [OrderStatus.WATCHING, OrderStatus.AWAITING_PAYMENT]
                ),
                DelegationOrder.category == OrderCategory.FLIGHT,
            )
            if order_ids is not None:
                stmt = stmt.where(DelegationOrder.id.in_(sorted(order_ids)))
            orders = session.scalars(stmt).all()
            active_ids: set[int] = set()
            for order in orders:
                active_ids.add(order.id)
                if not self._order_due(order, now, force=force):
                    skipped_not_due += 1
                    continue
                self._last_polled[order.id] = now
                cond = order.conditions or {}
                defs = leg_definitions(order)
                route = cond.get("route") or (defs[0]["route"] if defs else None)
                if not route or "-" not in str(route):
                    continue
                awaiting_payment = order.status is OrderStatus.AWAITING_PAYMENT
                latest_card = session.scalars(
                    select(DecisionCard)
                    .where(DecisionCard.order_id == order.id)
                    .order_by(DecisionCard.id.desc())
                    .limit(1)
                ).first()
                payment_payload: dict = {}
                if awaiting_payment and latest_card is not None and latest_card.status is CardStatus.CONFIRMED:
                    event_row = session.get(MonitorEvent, latest_card.event_id)
                    if event_row is not None:
                        payment_payload = event_row.payload or {}
                p_counts = passenger_counts_from_conditions(cond)
                base = {
                    "order_id": order.id,
                    "user_id": order.user_id,
                    "budget": leg_budget(order, defs[0]["id"] if defs else None),
                    "direct_only": cond.get("direct_only") == "true",
                    "cabin": cond.get("cabin"),
                    "airline": cond.get("airline"),
                    "time_pref": cond.get("time_pref"),
                    "flight_nos": {
                        x.strip().upper()
                        for x in str(cond.get("flight_no") or "").split(",")
                        if x.strip()
                    },
                    "last_price": order.last_notified_price,
                    "last_leg": order.last_notified_leg,
                    "last_at": order.last_notified_at,
                    "last_date": order.last_notified_date,
                    "last_flight": order.last_notified_flight,
                    "last_card_status": latest_card.status.value if latest_card else None,
                    "cooldown_seconds": self._re_alert_cooldown_seconds,
                    "arrive_before": cond.get("arrive_before"),
                    "max_duration_hours": cond.get("max_duration_hours"),
                    "min_checked_baggage_kg": cond.get("min_checked_baggage_kg"),
                    "refundable": cond.get("refundable"),
                    "changeable": cond.get("changeable"),
                    "fare_tier": cond.get("fare_tier"),
                    "awaiting_payment": awaiting_payment,
                    "payment_offer": None,
                    "passenger_counts": p_counts,
                    "budget_scope": "total"
                    if (cond.get("budget_scope") == "total" or p_counts)
                    else "per_ticket",
                }
                if awaiting_payment:
                    # 待付款期间继续盯这一程：跟踪用户正在付款的报价（价格/余票/官方链接）
                    if defs:
                        pay_leg = order.payment_leg or defs[0]["id"]
                        pdef = leg_definition(order, pay_leg) or defs[0]
                        pay_route = str(payment_payload.get("route") or pdef["route"])
                        pay_date = str(
                            payment_payload.get("date")
                            or ((pdef.get("dates") or [""])[0])
                            or ""
                        )
                    else:
                        pay_leg = None
                        pay_route = str(payment_payload.get("route") or route)
                        pay_date = str(
                            payment_payload.get("date")
                            or cond.get("date")
                            or cond.get("date_start")
                            or ""
                        )
                    if not pay_route or "-" not in pay_route or not pay_date or pay_date < today_iso:
                        continue
                    offer = {
                        "flight_no": str(
                            payment_payload.get("flight_no")
                            or order.last_notified_flight
                            or ""
                        ),
                        "date": pay_date,
                        "route": pay_route,
                        "price": int(
                            payment_payload.get("price")
                            or order.last_notified_price
                            or order.payment_total
                            or 0
                        ),
                        "url": str(
                            payment_payload.get("booking_url") or order.payment_url or ""
                        ),
                    }
                    legs.append(
                        {
                            **base,
                            "budget": leg_budget(order, pay_leg),
                            "leg": pay_leg,
                            "route": pay_route,
                            "dates": [pay_date],
                            "payment_offer": offer,
                        }
                    )
                    continue
                if defs:
                    for item in defs:
                        leg_route = str(item["route"])
                        leg_dates = [d for d in item.get("dates") or [] if d >= today_iso]
                        if not leg_route or "-" not in leg_route or not leg_dates:
                            continue
                        if leg_remaining(order, item["id"]) <= 0:
                            continue
                        legs.append(
                            {
                                **base,
                                "budget": leg_budget(order, item["id"]),
                                "leg": item["id"],
                                "route": leg_route,
                                "dates": leg_dates,
                            }
                        )
                    continue
                if int(order.quantity or 0) <= 0:
                    continue
                # 已过去的日期不再查询（避免把已起飞日期拿去查上游并污染来源健康度）
                dates = [d for d in self._window_dates(cond) if d >= today_iso]
                if dates:
                    legs.append({**base, "leg": None, "route": route, "dates": dates})
            # 清理已不在活跃状态的委托调度时间，避免无限增长（仅全量巡检时清理，避免定向查询误删其他单）
            if order_ids is None:
                self._last_polled = {
                    oid: ts for oid, ts in self._last_polled.items() if oid in active_ids
                }
        self._last_skipped_not_due = skipped_not_due
        return legs

    # ---- 待付款期间行情/链接监测 ----

    def _notify_payment_change(self, order, info: dict) -> None:
        notifier = self._notifier
        if notifier is None:
            return
        fn = getattr(notifier, "notify_payment_change", None)
        if fn is None:
            return
        try:
            fn(order, info)
        except Exception:  # noqa: BLE001  # 提醒失败不影响巡检主链路
            logger.exception("推送待付款状态变化失败（忽略）: order=%s", getattr(order, "id", None))

    def _check_payment_offer(self, leg: dict, results: dict) -> bool:
        """检查待付款订单锁定的航班现价/余票/官方链接是否变化；变化时写回执并提醒。"""
        offer = leg.get("payment_offer") or {}
        route = str(leg.get("route") or "")
        date_str = str(offer.get("date") or (leg.get("dates") or [""])[0])
        key = (route, date_str)
        if key not in results:
            return False
        flights = results.get(key)
        if flights is None:
            return False  # 来源失败：无法核实，不误报
        flight_no = str(offer.get("flight_no") or "").upper()
        now_local = shanghai_now()
        found = None
        for flight in flights:
            if flight_no and str(flight.get("flight_no") or "").upper() != flight_no:
                continue
            if int(flight.get("seats") or 0) <= 0:
                continue
            if self._is_departed(flight, now_local):
                continue
            found = flight
            break

        info: dict | None = None
        order = None
        with self._session_factory.begin() as session:
            order = session.get(DelegationOrder, leg["order_id"])
            if order is None or order.status is not OrderStatus.AWAITING_PAYMENT:
                return False
            prev = (
                order.payment_monitor_state
                if isinstance(order.payment_monitor_state, dict)
                else None
            )
            locked_price = int(
                offer.get("price") or order.last_notified_price or order.payment_total or 0
            )
            locked_url = str(offer.get("url") or order.payment_url or "")
            changes: list[tuple[str, str]] = []
            if found is None:
                state = {
                    "available": False,
                    "flight_no": flight_no,
                    "date": date_str,
                    "price": None,
                    "url": "",
                }
                was_available = prev is None or bool(prev.get("available", True))
                if was_available:
                    message = (
                        f"你正在付款的 {flight_no or '航班'}（{date_str}）已售罄/暂时查不到，"
                        "请先不要付款；可点「没付，继续盯」回蹲守，有票会再提醒。"
                    )
                    state.update(
                        {
                            "kind": "unavailable",
                            "notice": message,
                            "notified_at": now_utc().isoformat(),
                        }
                    )
                    info = {
                        "kind": "unavailable",
                        "message": message,
                        "flight_no": flight_no or None,
                        "date": date_str,
                        "old_price": locked_price or None,
                        "new_price": None,
                        "locked_price": locked_price or None,
                    }
                order.payment_monitor_state = state
            else:
                new_price = int(found.get("price") or 0)
                new_url = str(found.get("booking_url") or "")
                prev_available = bool(prev.get("available", True)) if prev is not None else True
                baseline_price = (
                    int(prev.get("price") or 0) if (prev and prev_available) else locked_price
                )
                baseline_url = (
                    str(prev.get("url") or "") if (prev and prev_available) else locked_url
                )
                if prev is not None and not prev_available:
                    changes.append(
                        (
                            "available_again",
                            f"之前售罄的 {flight_no or '航班'} 重新有票 ¥{new_price}，请尽快到官方页面确认下单。",
                        )
                    )
                if baseline_price and new_price < baseline_price:
                    changes.append(
                        (
                            "price_down",
                            f"你正在付款的 {flight_no or '航班'} 降价了："
                            f"¥{baseline_price} → ¥{new_price}，请到官方页面确认最新价格。",
                        )
                    )
                elif baseline_price and new_price > baseline_price:
                    changes.append(
                        (
                            "price_up",
                            f"你正在付款的 {flight_no or '航班'} 涨价了："
                            f"¥{baseline_price} → ¥{new_price}，请以官方页面为准；"
                            "不划算可点「没付，继续盯」。",
                        )
                    )
                if baseline_url and new_url and new_url != baseline_url:
                    changes.append(
                        (
                            "link_changed",
                            "官方购买链接已更新，请重新点击「去飞猪官方付款」使用最新链接。",
                        )
                    )
                state = {
                    "available": True,
                    "flight_no": flight_no,
                    "date": date_str,
                    "price": new_price,
                    "url": new_url,
                }
                if changes:
                    kind = "+".join(k for k, _ in changes)
                    message = "；".join(m for _, m in changes)
                    state.update(
                        {
                            "kind": kind,
                            "notice": message,
                            "notified_at": now_utc().isoformat(),
                        }
                    )
                    info = {
                        "kind": kind,
                        "message": message,
                        "flight_no": flight_no or None,
                        "date": date_str,
                        "old_price": baseline_price or None,
                        "new_price": new_price,
                        "locked_price": locked_price or None,
                        "link_changed": any(k == "link_changed" for k, _ in changes),
                    }
                    if new_url:
                        order.payment_url = new_url
                    record_receipt(
                        session,
                        order.id,
                        ReceiptAction.PAYMENT_CHANGE_NOTICE,
                        {
                            "kind": kind,
                            "flight_no": flight_no or None,
                            "date": date_str,
                            "old_price": baseline_price or None,
                            "new_price": new_price,
                            "locked_price": locked_price or None,
                            "link_changed": info["link_changed"],
                            "message": message,
                        },
                    )
                elif prev is not None and prev.get("notice"):
                    state.update(
                        {
                            "kind": prev.get("kind"),
                            "notice": prev.get("notice"),
                            "notified_at": prev.get("notified_at"),
                        }
                    )
                if new_url and order.payment_url != new_url:
                    order.payment_url = new_url
                order.payment_monitor_state = state
        if info is not None and order is not None:
            self._notify_payment_change(order, info)
            return True
        return False

    @staticmethod
    def _window_dates(cond: dict) -> list[str]:
        """委托单要盯的日期列表：单日，或日期窗口（最长 14 天）。"""
        if cond.get("date"):
            return [str(cond["date"])]
        start, end = cond.get("date_start"), cond.get("date_end")
        if not start or not end:
            return []
        try:
            d1 = date_cls.fromisoformat(str(start))
            d2 = date_cls.fromisoformat(str(end))
        except ValueError:
            return []
        if d2 < d1:
            return []
        days = min((d2 - d1).days + 1, _MAX_WINDOW_DAYS)
        return [(d1 + timedelta(days=i)).isoformat() for i in range(days)]

    # ---- 偏好过滤与候选挑选 ----

    @staticmethod
    def _is_departed(flight: dict, now_local: datetime | None = None) -> bool:
        """航班是否已起飞（或日期已过去）：已起飞的航班不能再推荐给用户。"""
        raw_date = str(flight.get("date") or "")[:10]
        if not raw_date:
            return False
        local_now = now_local or shanghai_now()
        today_iso = local_now.date().isoformat()
        if raw_date < today_iso:
            return True
        if raw_date > today_iso:
            return False
        raw_time = str(flight.get("depart_time") or "")[:5]
        try:
            dep_hour, dep_min = (int(x) for x in raw_time.split(":"))
        except (ValueError, TypeError):
            return False
        return (dep_hour, dep_min) <= (local_now.hour, local_now.minute)

    @staticmethod
    def _eligible(flight: dict, leg: dict, now_local: datetime | None = None) -> bool:
        return RealFlightPoller._ineligible_reason(flight, leg, now_local) is None

    @staticmethod
    def _ineligible_reason(
        flight: dict, leg: dict, now_local: datetime | None = None
    ) -> str | None:
        """返回不满足偏好的原因码；None 表示通过全部筛选（供诊断漏斗统计）。"""
        if not flight.get("flight_no") or flight.get("seats", 0) <= 0:
            return "sold_out_or_invalid"
        if RealFlightPoller._is_departed(flight, now_local):
            return "departed"
        if leg["direct_only"] and flight.get("journey_type") != "直达":
            return "not_direct"
        if leg["flight_nos"] and flight["flight_no"].upper() not in leg["flight_nos"]:
            return "flight_no_mismatch"
        cabin_cn = _CABIN_CN.get(str(leg["cabin"] or ""))
        if cabin_cn and cabin_cn not in str(flight.get("cabin_class") or ""):
            return "cabin_mismatch"
        airline = str(leg["airline"] or "")
        if airline:
            fa = str(flight.get("airline") or "")
            if not airline_matches(airline, fa):
                return "airline_mismatch"
        max_duration_hours = _to_int(leg.get("max_duration_hours"))
        if max_duration_hours:
            duration_min = _to_int(flight.get("duration_min")) or 0
            if duration_min > 0 and duration_min > max_duration_hours * 60:
                return "duration_exceeded"
        arrive_before = leg.get("arrive_before")
        if arrive_before:
            deadline = _to_minutes(arrive_before)
            dep = _to_minutes(str(flight.get("depart_time") or "")[:5])
            arr = _to_minutes(str(flight.get("arr_time") or "")[:5])
            duration_min = _to_int(flight.get("duration_min")) or 0
            if deadline is not None and dep is not None:
                if duration_min > 0:
                    arrival_total = dep + duration_min
                elif arr is not None:
                    arrival_total = arr + (1440 if arr < dep else 0)
                else:
                    arrival_total = None
                if arrival_total is not None and arrival_total > deadline:
                    return "arrive_too_late"
        min_baggage = _to_int(leg.get("min_checked_baggage_kg"))
        if min_baggage and min_baggage > 0:
            actual_baggage = _to_int(flight.get("baggage_kg"))
            if actual_baggage is None or actual_baggage < min_baggage:
                return "baggage_insufficient"
        for flag in ("refundable", "changeable"):
            preference = str(leg.get(flag) or "").strip().lower()
            if preference in ("true", "false"):
                actual = flight.get(flag)
                if actual is None or bool(actual) != (preference == "true"):
                    return f"{flag}_mismatch"
        wanted_tier = str(leg.get("fare_tier") or "").strip().lower()
        if wanted_tier:
            if infer_fare_tier(flight) != wanted_tier:
                return "fare_tier_mismatch"
        pref = leg["time_pref"]
        if pref:
            lo, hi = _TIME_WINDOWS.get(pref, (0, 24))
            try:
                hour = int(str(flight.get("depart_time") or "")[:2])
            except ValueError:
                return "time_pref_mismatch"
            if not (lo <= hour < hi):
                return "time_pref_mismatch"
        return None

    @staticmethod
    def _pick_candidate(eligible: list[dict], leg: dict, now: datetime | None = None) -> dict | None:
        """挑预算内最便宜、且值得再次打扰用户的航班。

        允许再次通知的情形：
        1. 比上次通知价更低（核心降价场景）；
        2. 同价但换了航班号/日期（上次那张错过或已售罄后，同预算内的新机会）；
        3. 上次卡片超时未确认（不是用户主动拒绝）且冷却时间已过，同一报价可再次提醒。
        用户主动拒绝后同价不重复打扰，只等更低价。
        """
        def effective_price(flight: dict) -> int:
            return int(flight.get("_effective_price", flight.get("price") or 0))

        budget = leg["budget"]
        in_budget = [f for f in eligible if budget is None or effective_price(f) <= budget]
        if not in_budget:
            return None
        best = in_budget[0]  # directed: 已按有效价格升序
        best_price = effective_price(best)
        last = leg["last_price"] if leg["last_leg"] == leg["leg"] else None
        if last is None:
            return best
        if best_price < last:
            return best
        last_date = leg.get("last_date")
        last_flight = leg.get("last_flight")
        changed = False
        if last_date and str(best.get("date") or "") != str(last_date):
            changed = True
        if last_flight and str(best.get("flight_no") or "").upper() != str(last_flight).upper():
            changed = True
        if best_price <= last and changed:
            return best
        if best_price == last and str(leg.get("last_card_status") or "") == CardStatus.EXPIRED.value:
            last_at = leg.get("last_at")
            current = now or now_utc()
            cooldown_seconds = float(leg.get("cooldown_seconds") or 0)
            if last_at is None or (current - last_at).total_seconds() >= cooldown_seconds:
                return best
        return None

    # ---- 并发查询（窗口 / 多航线） ----

    def _query_one(self, route: str, d: str) -> list[dict] | None:
        origin, dest = route.split("-", 1)
        return self._source.search_flights(origin, dest, d)

    def _timed_query(self, key: tuple[str, str]) -> tuple[list[dict] | None, float]:
        """执行单次数据源查询并计时；异常归一为 None（由健康度记失败）。"""
        started = time.perf_counter()
        try:
            flights = self._query_one(*key)
        except Exception:  # noqa: BLE001  # 单查询异常不影响整轮
            logger.warning("FlyAI 查询异常: %s", key, exc_info=True)
            flights = None
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return flights, elapsed_ms

    def _query_all_timed(
        self, keys: list[tuple[str, str]]
    ) -> tuple[dict[tuple[str, str], list[dict] | None], dict[tuple[str, str], float]]:
        """按 (航线, 日期) 并发查询并返回各自耗时；单查询直接同步，避免线程开销。"""
        results: dict[tuple[str, str], list[dict] | None] = {}
        latencies: dict[tuple[str, str], float] = {}
        if not keys:
            return results, latencies
        if len(keys) == 1:
            key = keys[0]
            results[key], latencies[key] = self._timed_query(key)
            return results, latencies
        workers = min(4, len(keys))
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="flyai") as pool:
            future_map = {pool.submit(self._timed_query, key): key for key in keys}
            for future in as_completed(future_map):
                key = future_map[future]
                try:
                    flights, elapsed = future.result()
                except Exception:  # noqa: BLE001  # 单查询异常不影响整轮
                    logger.warning("FlyAI 并发查询异常: %s", key, exc_info=True)
                    flights, elapsed = None, 0.0
                results[key] = flights
                latencies[key] = elapsed
        return results, latencies

    def _query_all(
        self, keys: list[tuple[str, str]]
    ) -> dict[tuple[str, str], list[dict] | None]:
        """兼容旧调用：只返回查询结果（计时版见 _query_all_timed）。"""
        results, _ = self._query_all_timed(keys)
        return results

    def _route_source(self, route: str) -> str:
        return f"{self._source_name}:{route}"

    def _record_outcome(
        self,
        key: tuple[str, str],
        flights: list[dict] | None,
        latency: float,
    ) -> None:
        """记录单次查询结果：同一失败同时计入全局源与该航线源（用于按航线隔离）。"""
        tracker = self._health
        if tracker is None:
            return
        sources = [self._source_name]
        if self._health_per_route:
            route_source = self._route_source(key[0])
            if route_source not in sources:
                sources.append(route_source)
        if flights is None:
            for source in sources:
                tracker.record_failure(
                    source,
                    error="FlyAI 查询失败（超时/空响应/解析失败）",
                    latency_ms=latency,
                )
        elif len(flights) == 0:
            # 空结果不再视为健康：可能是上游限流/风控/改版，记失败并纳入航线熔断
            for source in sources:
                tracker.record_failure(
                    source,
                    error="FlyAI 返回空结果（可能被限流或无航班）",
                    latency_ms=latency,
                )
        else:
            for source in sources:
                tracker.record_success(source, latency_ms=latency)

    def _record_outcomes(
        self,
        results: dict[tuple[str, str], list[dict] | None],
        latencies: dict[tuple[str, str], float],
    ) -> None:
        """按稳定顺序把本轮各查询结果写入健康度（并发完成顺序不影响熔断判定）。"""
        if self._health is None:
            return
        for key in sorted(results):
            self._record_outcome(key, results[key], latencies.get(key, 0.0))

    # ---- 价格记忆：趋势 / 快照 / 巡检日志 / 防重（单事务落库） ----

    def _history_lows(
        self, keys: list[tuple[str, str]], now: datetime
    ) -> dict[tuple[str, str], int | None]:
        """近 7 天同航线同日最低价：一条 SQL 查回该航线全部快照，再内存按 key 聚合。"""
        result: dict[tuple[str, str], int | None] = {key: None for key in keys}
        if not keys:
            return result
        wanted = set(keys)
        routes = list({route for route, _ in keys})
        cutoff = now - timedelta(days=7)
        lows: dict[tuple[str, str], int] = {}
        with self._session_factory() as session:
            rows = session.execute(
                select(
                    FlightPriceSnapshot.route,
                    FlightPriceSnapshot.date,
                    FlightPriceSnapshot.min_price,
                ).where(
                    FlightPriceSnapshot.checked_at >= cutoff,
                    FlightPriceSnapshot.route.in_(routes),
                    # 只与同一价格口径（含税估算价/票面价）比较，避免新旧口径混算近 7 天最低
                    FlightPriceSnapshot.price_basis == self._price_basis,
                )
            ).all()
        for route, d, price in rows:
            key = (route, d)
            if key not in wanted:
                continue
            if key not in lows or price < lows[key]:
                lows[key] = price
        for key in keys:
            result[key] = lows.get(key)
        return result

    def _history_offer_rows(self, keys, now: datetime) -> dict[tuple[str, str], list]:
        """近 7 天报价明细按 (route, date) 分组，用于按委托偏好计算“近 7 天最低”。"""
        grouped: dict[tuple[str, str], list] = {}
        if not keys:
            return grouped
        routes = sorted({route for route, _ in keys})
        dates = sorted({d for _, d in keys})
        cutoff = now - timedelta(days=7)
        with self._session_factory() as session:
            rows = session.scalars(
                select(FlightOfferSnapshot).where(
                    FlightOfferSnapshot.route.in_(routes),
                    FlightOfferSnapshot.date.in_(dates),
                    FlightOfferSnapshot.observed_at >= cutoff,
                    FlightOfferSnapshot.price_basis == self._price_basis,
                )
            ).all()
        wanted = set(keys)
        for row in rows:
            key = (row.route, row.date)
            if key in wanted:
                grouped.setdefault(key, []).append(row)
        return grouped

    def _persist_poll(
        self,
        results: dict[tuple[str, str], list[dict] | None],
        hits_by_query: dict[tuple[str, str], int],
        marks: list[tuple[int, int, str | None, str, str, datetime]],
        now: datetime,
        *,
        diagnostics: list[OrderPollDiagnostic] | None = None,
    ) -> None:
        """一次事务落库：行情快照 + 报价明细快照 + 巡检日志 + 诊断 + 委托单防重标记。"""
        snapshots: list[FlightPriceSnapshot] = []
        offers: list[FlightOfferSnapshot] = []
        logs: list[FlightPollLog] = []
        for (route, d), flights in results.items():
            failed = flights is None
            directs = 0
            min_price: int | None = None
            if flights:
                # 全部报价明细（含中转/超预算/非直飞）留作等待洞察的历史候选集
                for flight in flights:
                    offer_price = _to_int(flight.get("price"))
                    offer_no = str(flight.get("flight_no") or "")
                    if offer_price is None or offer_price <= 0 or not offer_no:
                        continue
                    baggage_raw = _parse_baggage_kg(flight.get("baggage_kg"))
                    offers.append(
                        FlightOfferSnapshot(
                            route=route,
                            date=str(flight.get("date") or d),
                            flight_no=offer_no,
                            airline=str(flight.get("airline") or ""),
                            journey_type=str(flight.get("journey_type") or ""),
                            depart_time=str(flight.get("depart_time") or ""),
                            arr_time=str(flight.get("arr_time") or ""),
                            duration_min=_to_int(flight.get("duration_min")),
                            cabin_class=str(flight.get("cabin_class") or ""),
                            seats=_to_int(flight.get("seats")),
                            price=offer_price,
                            price_basis=self._price_basis,
                            baggage_kg=baggage_raw,
                            refundable=flight.get("refundable"),
                            changeable=flight.get("changeable"),
                            source="real",
                            observed_at=now,
                        )
                    )
                directs_list = [
                    f for f in flights
                    if f["journey_type"] == "直达" and f["flight_no"] and f["seats"] > 0
                ]
                directs = len(directs_list)
                pool = directs_list or [f for f in flights if f["flight_no"] and f["seats"] > 0]
                if pool:
                    lowest = min(pool, key=lambda f: f["price"])
                    min_price = lowest["price"]
                    snapshots.append(
                        FlightPriceSnapshot(
                            route=route,
                            date=d,
                            min_price=min_price,
                            flight_no=lowest["flight_no"],
                            price_basis=self._price_basis,
                            checked_at=now,
                        )
                    )
            logs.append(
                FlightPollLog(
                    route=route,
                    query_date=d,
                    directs=directs,
                    min_price=min_price,
                    hits=hits_by_query.get((route, d), 0),
                    failed=failed,
                    created_at=now,
                )
            )
        with self._session_factory.begin() as session:
            if snapshots:
                session.add_all(snapshots)
            if offers:
                session.add_all(offers)
            if logs:
                session.add_all(logs)
            if diagnostics:
                session.add_all(diagnostics)
            for order_id, price, leg, notify_date, flight_no, notified_at in marks:
                order = session.get(DelegationOrder, order_id)
                if order is not None:
                    order.last_notified_price = price
                    order.last_notified_leg = leg
                    order.last_notified_at = notified_at
                    order.last_notified_date = notify_date
                    order.last_notified_flight = flight_no

    def _status_of(self, order_id: int) -> OrderStatus | None:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            return order.status if order is not None else None

    # ---- 事件发布（与 Mock 同一信封，走同一条链路） ----

    def set_fare_probe(self, fare_probe: Any) -> None:
        """挂载 AI 模拟下单核价智能体（命中候选时只读核验费用；失败保留本地估算）。"""
        self._fare_probe = fare_probe

    def _apply_fare_probe(self, candidate: dict, leg: dict) -> dict:
        """命中候选后尝试 AI 模拟下单核价；只更新候选副本，任何失败都不影响巡检。"""
        if self._fare_probe is None:
            return candidate
        route = str(leg.get("route") or candidate.get("route") or "")
        date_text = str(candidate.get("date") or "")
        try:
            result = self._fare_probe.probe_quote(
                candidate, route=route, date=date_text, user_id=leg.get("user_id")
            )
        except Exception as exc:  # noqa: BLE001  # 核价失败继续使用本地估算，不阻断盯票
            logger.warning("AI 模拟下单核价失败（保留本地估算）: %s", exc)
            return candidate
        if not isinstance(result, dict):
            return candidate
        try:
            price = int(result.get("price_per_person") or candidate.get("price") or 0)
            ticket_price = int(result.get("ticket_price") or candidate.get("ticket_price") or 0)
            airport_fee = int(result.get("airport_fee") or 0)
            fuel_surcharge = int(result.get("fuel_surcharge") or 0)
            tax = int(result.get("tax") or 0)
        except (TypeError, ValueError):
            return candidate
        if price <= 0:
            return candidate
        updated = dict(candidate)
        updated.update(
            {
                "price": price,
                "ticket_price": ticket_price,
                "airport_fee": airport_fee,
                "fuel_surcharge": fuel_surcharge,
                "tax": tax,
                "fare_source": result.get("fare_source"),
                "fare_verified": bool(result.get("verified")),
                "fare_source_label": result.get("fare_source_label"),
            }
        )
        counts = leg.get("passenger_counts")
        if counts:
            breakdown = passenger_fares_from_event(
                updated,
                self._fee_rule,
                adults=int(counts[0]),
                children=int(counts[1]),
                infants=int(counts[2]),
            )
            updated["passenger_fares"] = breakdown
            updated["_effective_price"] = (
                int(breakdown["total_price"])
                if leg.get("budget_scope") == "total"
                else int(updated["price"])
            )
        else:
            updated["_effective_price"] = int(updated["price"])
        return updated

    def _emit_price_event(
        self,
        route: str,
        d: str,
        flight: dict,
        competitors: list[dict],
        *,
        leg: str | None = None,
        trend: dict | None = None,
        health_label: str | None = None,
        passenger_fares: dict | None = None,
    ) -> dict:
        payload = {
            "flight_no": flight["flight_no"],
            "date": d,
            "route": route,
            "price": flight["price"],
            "seats": flight["seats"],
            "depart_time": flight["depart_time"],
            "arr_time": flight.get("arr_time") or "",
            "duration_min": flight["duration_min"],
            "stops": flight.get("stops"),
            "layover_min": flight.get("layover_min"),
            "segments": flight.get("segments") or [],
            "baggage_kg": flight.get("baggage_kg"),
            "refundable": flight.get("refundable"),
            "changeable": flight.get("changeable"),
            "airline": flight["airline"],
            "journey_type": flight.get("journey_type") or "",
            "cabin_class": flight.get("cabin_class") or "",
            "dep_airport": flight["dep_airport"],
            "arr_airport": flight["arr_airport"],
            "booking_url": flight["booking_url"],
            "source_type": "real",
            "checked_at": shanghai_now().strftime("%H:%M"),
            "competitors": [
                {
                    "flight_no": c["flight_no"],
                    "depart_time": c["depart_time"],
                    "arr_time": c.get("arr_time") or "",
                    "duration_min": c.get("duration_min") or 0,
                    "stops": c.get("stops"),
                    "baggage_kg": c.get("baggage_kg"),
                    "refundable": c.get("refundable"),
                    "changeable": c.get("changeable"),
                    "price": c["price"],
                    "seats": c["seats"],
                    "airline": c.get("airline") or "",
                    "journey_type": c.get("journey_type") or "",
                    **{
                        key: c[key]
                        for key in (
                            "ticket_price",
                            "airport_fee",
                            "fuel_surcharge",
                            "tax",
                            "fare_source",
                            "fare_verified",
                            "fare_source_label",
                        )
                        if c.get(key) is not None
                    },
                }
                for c in competitors
            ],
        }
        # 含税明细（票面价 + 机场建设费 + 燃油附加费）：FlyAI 只给票面价，其余为本地估算
        # 若命中候选已由 AI 模拟下单核价智能体核验/估算，一并带出费用来源与置信标记
        for key in (
            "ticket_price",
            "airport_fee",
            "fuel_surcharge",
            "tax",
            "fare_source",
            "fare_verified",
            "fare_source_label",
        ):
            if flight.get(key) is not None:
                payload[key] = flight[key]
        payload["fare_tier"] = str(flight.get("fare_tier") or infer_fare_tier(flight))
        if flight.get("fare_basis"):
            payload["fare_basis"] = flight["fare_basis"]
        if passenger_fares:
            payload["passenger_fares"] = passenger_fares
            payload["total_price"] = int(passenger_fares.get("total_price") or 0)
            payload["passengers"] = passenger_fares.get("passengers") or {}
        # 目的地城市 adcode：决策卡据此调用高德天气，让真实票价卡也带天气预报
        adcode = route_destination_adcode(route)
        if adcode:
            payload["adcode"] = adcode
        if leg:
            payload["leg"] = leg
        if trend:
            payload["trend"] = {k: v for k, v in trend.items() if v is not None}
        if health_label:
            payload["source_health"] = health_label
        event = {
            "event_id": f"evt-{uuid.uuid4().hex[:12]}",
            "source": EventSource.FLIGHT.value,
            "channel": EventChannel.OFFICIAL.value,
            "type": EventType.PRICE_DROP.value,
            "payload": payload,
            "occurred_at": now_utc().isoformat(timespec="seconds"),
        }
        with self._session_factory.begin() as session:
            session.add(
                MonitorEvent(
                    event_id=event["event_id"],
                    source=EventSource.FLIGHT,
                    channel=EventChannel.OFFICIAL,
                    type=EventType.PRICE_DROP,
                    payload=payload,
                    occurred_at=datetime.fromisoformat(event["occurred_at"]),
                )
            )
        self._bus.publish(event)
        return event

    async def run_forever(self, interval_seconds: float) -> None:
        """后台周期巡检；异常绝不外泄，子进程查询放到线程池避免阻塞事件循环。

        开启自适应轮询时，按最短到期间隔动态休眠（临近出发/高优先级委托更快巡检）。
        """
        base_interval = max(1.0, float(interval_seconds))
        while True:
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception:  # noqa: BLE001
                logger.exception("真实盯票巡检异常，本轮跳过")
            delay = self._next_sleep_seconds(base_interval)
            await asyncio.sleep(max(1.0, delay))

    # ---- 免打扰补发前的实时复核 ----

    def revalidate_event(self, event: dict) -> dict | None:
        """复核一条真实航班暂存事件：重新查价/查余票。

        返回更新后的事件（保留原 event_id，更新价格/余票/链接/查询时间并同步写回事件行）；
        航班已售罄、已起飞或来源不可用（None）时返回 None，避免早上补发隔夜失效报价。
        Mock 事件原样返回。
        """
        payload = (event or {}).get("payload") or {}
        if str(payload.get("source_type") or "") != "real":
            return event
        route = str(payload.get("route") or "")
        date = str(payload.get("date") or "")
        flight_no = str(payload.get("flight_no") or "").upper()
        if "-" not in route or not date:
            return event
        if date < shanghai_now().date().isoformat():
            return None
        try:
            flights = self._query_one(route, date)
        except Exception:  # noqa: BLE001
            logger.warning("免打扰补发复核查询失败: %s %s", route, date, exc_info=True)
            return None
        if not flights:
            return None
        local_now = shanghai_now()
        matched = None
        for flight in flights:
            if str(flight.get("flight_no") or "").upper() != flight_no:
                continue
            if int(flight.get("seats") or 0) <= 0:
                continue
            if self._is_departed(flight, local_now):
                continue
            matched = flight
            break
        if matched is None:
            return None
        # 乘客构成订单：复核时按最新票价重算整单总价/分项
        counts_doc = payload.get("passengers") if isinstance(payload.get("passengers"), dict) else None
        if not counts_doc and isinstance(payload.get("passenger_fares"), dict):
            counts_doc = payload["passenger_fares"].get("passengers")
        if counts_doc:
            breakdown = passenger_fares_from_event(
                matched,
                self._fee_rule,
                adults=int(counts_doc.get("adults") or 1),
                children=int(counts_doc.get("children") or 0),
                infants=int(counts_doc.get("infants") or 0),
            )
            payload["passenger_fares"] = breakdown
            payload["total_price"] = breakdown["total_price"]
            payload["passengers"] = breakdown["passengers"]
        updated_payload = dict(payload)
        for key in (
            "price",
            "seats",
            "depart_time",
            "duration_min",
            "airline",
            "journey_type",
            "cabin_class",
            "dep_airport",
            "arr_airport",
            "booking_url",
            "ticket_price",
            "airport_fee",
            "fuel_surcharge",
            "tax",
            "fare_source",
            "fare_verified",
            "fare_source_label",
            "baggage_kg",
            "refundable",
            "changeable",
            "fare_basis",
            "fare_tier",
        ):
            if key in matched:
                updated_payload[key] = matched[key]
            elif key in (
                "ticket_price",
                "airport_fee",
                "fuel_surcharge",
                "fare_source",
                "fare_verified",
                "fare_source_label",
            ):
                updated_payload.pop(key, None)
        updated_payload["checked_at"] = local_now.strftime("%H:%M")
        # 复核后价格可能变化：去掉基于旧价的趋势理由，避免卡片写错“比上次便宜”
        updated_payload.pop("trend", None)
        updated_event = {**event, "payload": updated_payload}
        with self._session_factory.begin() as session:
            row = session.scalars(
                select(MonitorEvent).where(MonitorEvent.event_id == event.get("event_id"))
            ).one_or_none()
            if row is not None:
                row.payload = updated_payload
        return updated_event
