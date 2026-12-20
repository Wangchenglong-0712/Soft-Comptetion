"""真实机票盯票：飞猪 FlyAI CLI 数据源 + 轮询降价事件。

数据源为阿里官方开源的 @fly-ai/flyai-cli（飞猪真实库存，体验模式免 Key），
subprocess 调用、单行 JSON 输出。任何失败一律静默降级，绝不影响主链路。

触发语义：直达航班价格 ≤ 蹲守预算，且（首次见到 或 低于上次通知价）→ 发事件；
同价不重复打扰。事件走与 Mock 完全相同的总线与监视引擎链路。
"""

from __future__ import annotations

import asyncio
import json
import logging
import subprocess
import time
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.enums import EventChannel, EventSource, EventType, OrderCategory, OrderStatus
from app.models import DelegationOrder, MonitorEvent
from app.services.clock import now_utc

logger = logging.getLogger(__name__)


def _to_int(value) -> int | None:
    try:
        return int(float(str(value)))
    except (TypeError, ValueError):
        return None


class FlyAISource:
    """飞猪 FlyAI CLI 封装：search-flight → 结构化航班列表。"""

    def __init__(self, cli_path: str, *, timeout_seconds: float = 45.0, retries: int = 1) -> None:
        self._cli = cli_path
        self._timeout = timeout_seconds
        self._retries = max(0, retries)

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
            parsed = self._parse_item(item, date)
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
    def _parse_item(item: dict, fallback_date: str) -> dict | None:
        journeys = item.get("journeys") or []
        segments = (journeys[0].get("segments") or []) if journeys else []
        if not segments:
            return None
        seg = segments[0]
        price = _to_int(item.get("ticketPrice"))
        if price is None or price <= 0:
            return None
        dep_dt = str(seg.get("depDateTime") or "")
        return {
            "flight_no": str(seg.get("marketingTransportNo") or ""),
            "airline": str(seg.get("marketingTransportName") or ""),
            "journey_type": str(journeys[0].get("journeyType") or ""),
            "depart_time": dep_dt[11:16] if len(dep_dt) >= 16 else "",
            "date": dep_dt[:10] or fallback_date,
            "price": price,
            "seats": _to_int(seg.get("quantity")) or 0,
            "duration_min": _to_int(journeys[0].get("totalDuration")) or 0,
            "dep_airport": str(seg.get("depStationName") or ""),
            "arr_airport": str(seg.get("arrStationName") or ""),
            "booking_url": str(item.get("jumpUrl") or ""),
        }


class RealFlightPoller:
    """真实盯票循环：轮询飞猪现价 → 预算内降价事件走同一条总线。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        bus,
        source: FlyAISource,
    ) -> None:
        self._session_factory = session_factory
        self._bus = bus
        self._source = source
        # 委托单 → 上次通知的最优价；只有更便宜才再通知（同价/换更贵航班不打扰）。
        # 按委托单维度而非全局：新委托单不会被旧单的防重记录饿死。
        self._notified: dict[int, int] = {}

    # ---- 巡检 ----

    def poll_once(self) -> dict[str, int]:
        stats = {"queries": 0, "events": 0, "failed": 0, "directs": 0}
        orders = self._watching_orders()
        # 同一 (航线, 日期) 只查一次，各委托单按自己的预算分别决策
        grouped: dict[tuple[str, str], list[dict]] = {}
        for order in orders:
            grouped.setdefault((order["route"], order["date"]), []).append(order)

        for (route, date), group in grouped.items():
            origin, dest = route.split("-", 1)
            flights = self._source.search_flights(origin, dest, date)
            stats["queries"] += 1
            if not flights:
                stats["failed"] += 1
                continue
            directs = [
                f
                for f in flights
                if f["journey_type"] == "直达" and f["flight_no"] and f["seats"] > 0
            ]
            directs.sort(key=lambda f: f["price"])  # 最便宜优先
            stats["directs"] += len(directs)

            for order in group:
                candidate = self._pick_candidate(directs, order)
                if candidate is None:
                    continue
                competitors = [f for f in directs if f["flight_no"] != candidate["flight_no"]][:2]
                self._emit_price_event(route, date, candidate, competitors)
                stats["events"] += 1
                # 只在事件真的让该单进入 TRIGGERED（生成了决策卡）时记防重，
                # 避免被别的单抢先触发而白白吃掉本单的通知机会
                if self._status_of(order["id"]) is OrderStatus.TRIGGERED:
                    self._notified[order["id"]] = candidate["price"]
        return stats

    def _pick_candidate(self, directs: list[dict], order: dict) -> dict | None:
        """为单个委托单挑预算内最便宜且“比上次通知价更低”的直达航班。"""
        budget = order["budget"]
        in_budget = [
            f for f in directs if budget is None or f["price"] <= budget
        ]
        if not in_budget:
            return None
        best = in_budget[0]  # directs 已按价格升序
        last = self._notified.get(order["id"])
        if last is not None and best["price"] >= last:
            return None  # 没有更便宜的（同价或换更贵航班都不打扰）
        return best

    def reset_notified(self) -> None:
        """清空防重状态（演示重置用：重置后手动巡检立即生效）。"""
        self._notified.clear()

    def _watching_orders(self) -> list[dict]:
        """蹲守中的机票委托单（target 已由路由级条件决定，不锁航班号）。"""
        result: list[dict] = []
        with self._session_factory() as session:
            orders = session.scalars(
                select(DelegationOrder).where(
                    DelegationOrder.status == OrderStatus.WATCHING,
                    DelegationOrder.category == OrderCategory.FLIGHT,
                )
            ).all()
            for order in orders:
                route = (order.conditions or {}).get("route")
                date = (order.conditions or {}).get("date")
                if not route or "-" not in route or not date:
                    continue
                result.append(
                    {"id": order.id, "route": route, "date": date, "budget": order.budget_max}
                )
        return result

    def _status_of(self, order_id: int) -> OrderStatus | None:
        with self._session_factory() as session:
            order = session.get(DelegationOrder, order_id)
            return order.status if order is not None else None

    # ---- 事件发布（与 Mock 同一信封，走同一条链路） ----

    def _emit_price_event(
        self, route: str, date: str, flight: dict, competitors: list[dict]
    ) -> dict:
        payload = {
            "flight_no": flight["flight_no"],
            "date": date,
            "route": route,
            "price": flight["price"],
            "seats": flight["seats"],
            "depart_time": flight["depart_time"],
            "duration_min": flight["duration_min"],
            "airline": flight["airline"],
            "dep_airport": flight["dep_airport"],
            "arr_airport": flight["arr_airport"],
            "booking_url": flight["booking_url"],
            "source_type": "real",
            "competitors": [
                {
                    "flight_no": c["flight_no"],
                    "depart_time": c["depart_time"],
                    "price": c["price"],
                    "seats": c["seats"],
                }
                for c in competitors
            ],
        }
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
