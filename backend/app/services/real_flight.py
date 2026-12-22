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
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import contextmanager
from datetime import date as date_cls
from datetime import datetime, timedelta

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
)
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    MonitorEvent,
)
from app.services.city_adcode import route_destination_adcode
from app.services.clock import now_utc, shanghai_now, utc_to_local
from app.services.price_history import airline_matches, offer_matches_leg
from app.services.trip_legs import is_round_trip, leg_remaining
from app.services.flight_fees import (
    PRICE_BASIS_FINAL,
    PRICE_BASIS_TICKET,
    FlightFeeRule,
    compute_flight_fees,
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
    ) -> None:
        self._cli = cli_path
        self._timeout = timeout_seconds
        self._retries = max(0, retries)
        self._fee_rule = fee_rule or FlightFeeRule()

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
            data = json.loads(proc.stdout.strip())
        except (json.JSONDecodeError, ValueError):
            logger.warning("FlyAI 输出不是合法 JSON，忽略本轮")
            return None
        items = ((data.get("data") or {}).get("itemList")) or []
        flights: list[dict] = []
        for item in items:
            parsed = self._parse_item(item, date, self._fee_rule)
            if parsed:
                flights.append(parsed)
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
            logger.warning("FlyAI CLI 调用失败: %s", exc)
            return None
        if proc.returncode != 0:
            logger.warning("FlyAI CLI 退出码 %s: %s", proc.returncode, (proc.stderr or "")[:200])
            return None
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
            "seats": _to_int(seg.get("quantity")) or 0,
            "cabin_class": str(seg.get("seatClassName") or ""),
            "duration_min": duration_min,
            "stops": max(0, len(segments) - 1),
            "layover_min": layover_min,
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
        else:
            price = int(final_price or 0)
            ticket_out = airport_fee = fuel = None
        if price <= 0:
            return None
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
            "seats": seats,
            "cabin_class": cabin,
            "duration_min": duration_min,
            "stops": stops,
            "layover_min": _to_int(self._first(item, "layover_min", "layoverMin")),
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
            logger.warning("第二数据源 %s 查询失败（%s→%s %s）: %s", self.name, origin, dest, date, exc)
            return None
        if not isinstance(data, dict):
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
    ) -> None:
        self._session_factory = session_factory
        self._bus = bus
        self._source = source
        self._source_name = source_name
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

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """与巡检互斥（演示重置/预置时持有，避免巡检结果写回已清空的现场）。"""
        with self._lock:
            yield

    # ---- 巡检主流程 ----

    def poll_once(self) -> dict[str, int]:
        """巡检入口：同一实例上的并发调用（定时 + 手动）会排队串行执行。"""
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
                    return self._poll_once_locked()
            return self._poll_once_locked()

    def _poll_once_locked(self) -> dict[str, int]:
        stats = {"queries": 0, "events": 0, "failed": 0, "directs": 0}
        legs = self._watching_legs()
        if not legs:
            return stats

        # 同一 (航线, 日期) 只查一次
        keys = sorted({(leg["route"], d) for leg in legs for d in leg["dates"]})
        tracker = self._health
        decision = (
            tracker.allow_request(self._source_name)
            if tracker is not None
            else CircuitDecision(allowed=True, state="closed")
        )
        if not decision.allowed:
            # 熔断开启：本轮跳过真实查询（不调用数据源、不写快照/日志、不影响 Mock 注入）
            stats["skipped"] = True
            stats["circuit_state"] = decision.state
            stats["retry_after_seconds"] = round(decision.retry_after_seconds, 1)
            return stats

        results: dict[tuple[str, str], list[dict] | None] = {}
        latencies: dict[tuple[str, str], float] = {}
        if decision.probe:
            # 半开状态：只放行 1 次试探；试探成功恢复 closed 后再查剩余查询
            probe_key = keys[0]
            flights, elapsed = self._timed_query(probe_key)
            results[probe_key] = flights
            latencies[probe_key] = elapsed
            if tracker is not None:
                if flights is None:
                    tracker.record_failure(
                        self._source_name, error="FlyAI 试探查询失败", latency_ms=elapsed
                    )
                else:
                    tracker.record_success(self._source_name, latency_ms=elapsed)
            if flights is not None and len(keys) > 1:
                rest_results, rest_latencies = self._query_all_timed(keys[1:])
                results.update(rest_results)
                latencies.update(rest_latencies)
                if tracker is not None:
                    self._record_outcomes(rest_results, rest_latencies)
        else:
            # 并发查询：窗口/多航线时 N 次串行子进程调用 → 最多 4 路并发（约 1 次耗时）
            results, latencies = self._query_all_timed(keys)
            if tracker is not None:
                self._record_outcomes(results, latencies)

        health_snapshot = tracker.status(self._source_name) if tracker is not None else None
        health_label = "healthy"
        if any(flights is None for flights in results.values()) or (
            health_snapshot is not None and health_snapshot.get("state") != "closed"
        ):
            health_label = "degraded"

        stats["queries"] = len(results)
        for flights in results.values():
            if flights is None:
                stats["failed"] += 1
                continue
            stats["directs"] += len(
                [f for f in flights if f["journey_type"] == "直达" and f["flight_no"] and f["seats"] > 0]
            )

        now = now_utc()
        hist_lows = self._history_lows(keys, now)  # 单条聚合查询（在本轮写入前读历史）
        hist_offers = self._history_offer_rows(keys, now)  # 报价明细（按偏好过滤“近 7 天最低”）

        hits_by_query: dict[tuple[str, str], int] = {}
        # (order_id, price, leg, date, flight_no, notified_at)
        marks: list[tuple[int, int, str | None, str, str, datetime]] = []
        for leg in legs:
            # 同一委托单的多程（往返回程）：前序程已触发时，后续程本轮跳过
            if self._status_of(leg["order_id"]) is not OrderStatus.WATCHING:
                continue
            eligible: list[dict] = []
            for d in leg["dates"]:
                for flight in results.get((leg["route"], d)) or []:
                    if self._eligible(flight, leg):
                        eligible.append(flight)
            if not eligible:
                continue
            eligible.sort(key=lambda f: f["price"])
            candidate = self._pick_candidate(eligible, leg, now)
            if candidate is None:
                continue
            d = candidate["date"]
            key = (leg["route"], d)
            offer_rows = hist_offers.get(key) or []
            if offer_rows:
                matched_prices = [
                    int(o.price) for o in offer_rows if offer_matches_leg(o, leg)
                ]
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
            )
            stats["events"] += 1
            hits_by_query[(leg["route"], d)] = hits_by_query.get((leg["route"], d), 0) + 1
            # 只在事件真的让该单进入 TRIGGERED（生成了决策卡）时记防重，
            # 避免被别的单抢先触发而白白吃掉本单的通知机会
            if self._status_of(leg["order_id"]) is OrderStatus.TRIGGERED:
                marks.append(
                    (
                        leg["order_id"],
                        candidate["price"],
                        leg["leg"],
                        d,
                        str(candidate["flight_no"]),
                        now,
                    )
                )

        # 快照 + 巡检日志 + 防重标记 合并为一个写事务（一次提交）
        self._persist_poll(results, hits_by_query, marks, now)
        return stats

    # ---- 委托单 → 蹲守“程”（单程 / 往返两程 / 日期窗口） ----

    def _watching_legs(self) -> list[dict]:
        legs: list[dict] = []
        today_iso = shanghai_now().date().isoformat()
        with self._session_factory() as session:
            orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status == OrderStatus.WATCHING,
                    DelegationOrder.category == OrderCategory.FLIGHT,
                )
            ).all()
            for order in orders:
                cond = order.conditions or {}
                route = cond.get("route")
                if not route or "-" not in route:
                    continue
                latest_card = session.scalars(
                    select(DecisionCard)
                    .where(DecisionCard.order_id == order.id)
                    .order_by(DecisionCard.id.desc())
                    .limit(1)
                ).first()
                base = {
                    "order_id": order.id,
                    "budget": order.budget_max,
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
                }
                if is_round_trip(order):
                    out_date = str(cond.get("date") or "")
                    back_date = str(cond.get("back_date") or "")
                    if out_date and out_date >= today_iso and leg_remaining(order, "out") > 0:
                        legs.append(
                            {**base, "leg": "out", "route": route, "dates": [out_date]}
                        )
                    if back_date and back_date >= today_iso and leg_remaining(order, "back") > 0:
                        legs.append(
                            {
                                **base,
                                "leg": "back",
                                "route": str(cond.get("back_route") or ""),
                                "dates": [back_date],
                            }
                        )
                    continue
                if int(order.quantity or 0) <= 0:
                    continue
                # 已过去的日期不再查询（避免把已起飞日期拿去查上游并污染来源健康度）
                dates = [d for d in self._window_dates(cond) if d >= today_iso]
                if dates:
                    legs.append({**base, "leg": None, "route": route, "dates": dates})
        return legs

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
        if not flight.get("flight_no") or flight.get("seats", 0) <= 0:
            return False
        if RealFlightPoller._is_departed(flight, now_local):
            return False
        if leg["direct_only"] and flight.get("journey_type") != "直达":
            return False
        if leg["flight_nos"] and flight["flight_no"].upper() not in leg["flight_nos"]:
            return False
        cabin_cn = _CABIN_CN.get(str(leg["cabin"] or ""))
        if cabin_cn and cabin_cn not in str(flight.get("cabin_class") or ""):
            return False
        airline = str(leg["airline"] or "")
        if airline:
            fa = str(flight.get("airline") or "")
            if not airline_matches(airline, fa):
                return False
        max_duration_hours = _to_int(leg.get("max_duration_hours"))
        if max_duration_hours:
            duration_min = _to_int(flight.get("duration_min")) or 0
            if duration_min > 0 and duration_min > max_duration_hours * 60:
                return False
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
                    return False
        pref = leg["time_pref"]
        if pref:
            lo, hi = _TIME_WINDOWS.get(pref, (0, 24))
            try:
                hour = int(str(flight.get("depart_time") or "")[:2])
            except ValueError:
                return False
            if not (lo <= hour < hi):
                return False
        return True

    @staticmethod
    def _pick_candidate(eligible: list[dict], leg: dict, now: datetime | None = None) -> dict | None:
        """挑预算内最便宜、且值得再次打扰用户的航班。

        允许再次通知的情形：
        1. 比上次通知价更低（核心降价场景）；
        2. 同价但换了航班号/日期（上次那张错过或已售罄后，同预算内的新机会）；
        3. 上次卡片超时未确认（不是用户主动拒绝）且冷却时间已过，同一报价可再次提醒。
        用户主动拒绝后同价不重复打扰，只等更低价。
        """
        budget = leg["budget"]
        in_budget = [f for f in eligible if budget is None or f["price"] <= budget]
        if not in_budget:
            return None
        best = in_budget[0]  # directed: 已按价格升序
        last = leg["last_price"] if leg["last_leg"] == leg["leg"] else None
        if last is None:
            return best
        if best["price"] < last:
            return best
        last_date = leg.get("last_date")
        last_flight = leg.get("last_flight")
        changed = False
        if last_date and str(best.get("date") or "") != str(last_date):
            changed = True
        if last_flight and str(best.get("flight_no") or "").upper() != str(last_flight).upper():
            changed = True
        if best["price"] <= last and changed:
            return best
        if best["price"] == last and str(leg.get("last_card_status") or "") == CardStatus.EXPIRED.value:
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

    def _record_outcomes(
        self,
        results: dict[tuple[str, str], list[dict] | None],
        latencies: dict[tuple[str, str], float],
    ) -> None:
        """按稳定顺序把本轮各查询结果写入健康度（并发完成顺序不影响熔断判定）。"""
        if self._health is None:
            return
        for key in sorted(results):
            flights = results[key]
            latency = latencies.get(key, 0.0)
            if flights is None:
                self._health.record_failure(
                    self._source_name,
                    error="FlyAI 查询失败（超时/空响应/解析失败）",
                    latency_ms=latency,
                )
            else:
                self._health.record_success(self._source_name, latency_ms=latency)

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
    ) -> None:
        """一次事务落库：行情快照 + 报价明细快照 + 巡检日志 + 委托单防重标记。"""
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
                    offers.append(
                        FlightOfferSnapshot(
                            route=route,
                            date=str(flight.get("date") or d),
                            flight_no=offer_no,
                            airline=str(flight.get("airline") or ""),
                            journey_type=str(flight.get("journey_type") or ""),
                            depart_time=str(flight.get("depart_time") or ""),
                            cabin_class=str(flight.get("cabin_class") or ""),
                            seats=_to_int(flight.get("seats")),
                            price=offer_price,
                            price_basis=self._price_basis,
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
                    "price": c["price"],
                    "seats": c["seats"],
                    "airline": c.get("airline") or "",
                    "journey_type": c.get("journey_type") or "",
                    **{
                        key: c[key]
                        for key in ("ticket_price", "airport_fee", "fuel_surcharge")
                        if c.get(key) is not None
                    },
                }
                for c in competitors
            ],
        }
        # 含税明细（票面价 + 机场建设费 + 燃油附加费）：FlyAI 只给票面价，其余为本地估算
        for key in ("ticket_price", "airport_fee", "fuel_surcharge"):
            if flight.get(key) is not None:
                payload[key] = flight[key]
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
        """后台周期巡检；异常绝不外泄，子进程查询放到线程池避免阻塞事件循环。"""
        while True:
            try:
                await asyncio.to_thread(self.poll_once)
            except Exception:  # noqa: BLE001
                logger.exception("真实盯票巡检异常，本轮跳过")
            await asyncio.sleep(interval_seconds)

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
        ):
            if key in matched:
                updated_payload[key] = matched[key]
            elif key in ("ticket_price", "airport_fee", "fuel_surcharge"):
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
