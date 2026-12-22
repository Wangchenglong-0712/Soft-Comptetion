"""真实盯票测试：数据解析、轮询触发语义、偏好/窗口/往返、趋势与快照、付款闭环。"""

import json
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.executor import ExecutionError, Executor
from app.engines.monitor_engine import MonitorEngine
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.models import (
    DelegationOrder,
    DecisionCard,
    FlightPollLog,
    FlightPriceSnapshot,
    MonitorEvent,
    Receipt,
)
from app.services.clock import now_utc
from app.services.real_flight import (
    FailoverFlightSource,
    FlyAISource,
    HttpFlightSource,
    RealFlightPoller,
)

from factories import make_order

# 实测 FlyAI 输出样例（截取的关键结构）
FLYAI_SAMPLE = {
    "status": 0,
    "message": "success",
    "data": {
        "itemList": [
            {
                "journeys": [
                    {
                        "journeyType": "直达",
                        "totalDuration": "185",
                        "segments": [
                            {
                                "depCityName": "泉州",
                                "arrCityName": "成都",
                                "depDateTime": "2027-02-14 18:50:00",
                                "arrStationName": "天府机场",
                                "depStationName": "泉州晋江国际机场",
                                "marketingTransportName": "深航",
                                "marketingTransportNo": "ZH9494",
                                "quantity": "9",
                                "seatClassName": "经济舱",
                                "transportType": "飞机",
                            }
                        ],
                    }
                ],
                "jumpUrl": "https://router.feizhu.com/multi/webview?url=sample",
                "ticketPrice": "960.00",
            },
            {
                "journeys": [
                    {
                        "journeyType": "中转",
                        "totalDuration": "645",
                        "segments": [
                            {
                                "depCityName": "福州",
                                "arrCityName": "广州",
                                "depDateTime": "2027-02-14 23:15:00",
                                "marketingTransportName": "奥凯",
                                "marketingTransportNo": "BK3014",
                                "quantity": "9",
                                "transportType": "飞机",
                            },
                            {
                                "depCityName": "广州",
                                "arrCityName": "成都",
                                "arrDateTime": "2027-02-15 10:00:00",
                                "marketingTransportNo": "CA2654",
                                "quantity": "8",
                                "transportType": "飞机",
                            },
                        ],
                    }
                ],
                "jumpUrl": "https://router.feizhu.com/multi/webview?url=sample2",
                "ticketPrice": "576.00",
            },
        ]
    },
}


class FakeFlyAISource:
    """数据源桩：可编程返回航班列表；查询日期自动填进每个航班。"""

    def __init__(self, flights_by_query: dict[tuple[str, str, str], list[dict] | None]) -> None:
        self._data = flights_by_query
        self.calls: list[tuple[str, str, str]] = []

    def search_flights(self, origin: str, dest: str, date: str) -> list[dict] | None:
        self.calls.append((origin, dest, date))
        flights = self._data.get((origin, dest, date))
        if flights is None:
            return None
        return [{**f, "date": f.get("date") or date} for f in flights]


def _flight(
    flight_no: str,
    price: int,
    *,
    seats: int = 9,
    depart: str = "18:50",
    journey: str = "直达",
    cabin: str = "经济舱",
    airline: str = "深航",
) -> dict:
    return {
        "flight_no": flight_no,
        "airline": airline,
        "journey_type": journey,
        "depart_time": depart,
        "date": "",
        "price": price,
        "seats": seats,
        "cabin_class": cabin,
        "duration_min": 185,
        "dep_airport": "福州长乐",
        "arr_airport": "成都天府",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
    }


def _watching_order_id(
    session_factory,
    *,
    budget: int | None = 1000,
    quantity: int = 2,
    conditions: dict | None = None,
    target: str = "福州-成都",
) -> int:
    cond = conditions or {"route": "福州-成都", "date": "2027-02-14"}
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            target=target,
            quantity=quantity,
            budget_max=budget,
        )
        order.status = OrderStatus.WATCHING
        order.conditions = cond
        session.add(order)
        session.flush()
        return order.id


# ---------- FlyAI 输出解析与重试 ----------


def test_flyai_parse_extracts_structured_flights():
    flights = [FlyAISource._parse_item(item, "2027-02-14") for item in FLYAI_SAMPLE["data"]["itemList"]]
    flights = [f for f in flights if f]

    direct = flights[0]
    assert direct["flight_no"] == "ZH9494"
    # 含税估算价 = 票面价 + 机场建设费(50) + 燃油附加费(泉州→成都 >800km：150)
    assert direct["ticket_price"] == 960
    assert direct["airport_fee"] == 50
    assert direct["fuel_surcharge"] == 150
    assert direct["price"] == 1160
    assert direct["seats"] == 9
    assert direct["depart_time"] == "18:50"
    assert direct["journey_type"] == "直达"
    assert direct["cabin_class"] == "经济舱"
    assert direct["booking_url"].startswith("https://router.feizhu.com")

    # 中转按航段逐段累加：福州→广州(≤800km: 50+80) + 广州→成都(>800km: 50+150)
    transfer = flights[1]
    assert transfer["journey_type"] == "中转"
    assert transfer["ticket_price"] == 576
    assert transfer["airport_fee"] == 100
    assert transfer["fuel_surcharge"] == 230
    assert transfer["price"] == 906


def test_flyai_search_retries_once_on_failure(monkeypatch):
    """网络抖动（fetch failed）→ 自动重试一次，第二次成功仍返回结果。"""
    from app.services import real_flight

    calls = {"n": 0}
    sample = json.dumps(FLYAI_SAMPLE)

    def fake_run(args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            return subprocess.CompletedProcess(args, 1, "", "TypeError: fetch failed")
        return subprocess.CompletedProcess(args, 0, sample, "")

    monkeypatch.setattr(real_flight.subprocess, "run", fake_run)
    monkeypatch.setattr(real_flight.time, "sleep", lambda _: None)

    flights = FlyAISource("flyai").search_flights("福州", "成都", "2027-02-14")

    assert calls["n"] == 2
    assert flights is not None and len(flights) == 2
    assert flights[0]["flight_no"] == "ZH9494"


def test_flyai_search_returns_none_after_all_retries_fail(monkeypatch):
    from app.services import real_flight

    def fake_run(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "", "fetch failed")

    monkeypatch.setattr(real_flight.subprocess, "run", fake_run)
    monkeypatch.setattr(real_flight.time, "sleep", lambda _: None)

    assert FlyAISource("flyai").search_flights("福州", "成都", "2027-02-14") is None


def test_flyai_contract_malformed_output_timeout_and_bad_items(monkeypatch):
    """数据源契约：非法 JSON / 超时 / 缺字段 item 不应抛出未捕获异常。"""
    from app.services import real_flight

    # 非法 JSON → None
    monkeypatch.setattr(
        real_flight.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, "not-json", ""),
    )
    assert FlyAISource("flyai").search_flights("福州", "成都", "2027-02-14") is None

    # 超时 → _run_cli 返回 None，不向外抛异常
    def timeout_run(args, **kwargs):
        raise subprocess.TimeoutExpired(cmd=args, timeout=kwargs.get("timeout", 1))

    monkeypatch.setattr(real_flight.subprocess, "run", timeout_run)
    assert FlyAISource("flyai").search_flights("福州", "成都", "2027-02-14") is None

    # 缺字段/脏数据 item 被跳过，不影响其他正常航班
    sample = {
        "status": 0,
        "data": {
            "itemList": [
                {"journeys": []},
                {"ticketPrice": "abc", "journeys": [{"segments": []}]},
                FLYAI_SAMPLE["data"]["itemList"][0],
            ]
        },
    }
    monkeypatch.setattr(
        real_flight.subprocess,
        "run",
        lambda args, **kwargs: subprocess.CompletedProcess(
            args, 0, json.dumps(sample, ensure_ascii=False), ""
        ),
    )
    flights = FlyAISource("flyai").search_flights("福州", "成都", "2027-02-14")
    assert flights is not None and len(flights) == 1
    assert flights[0]["flight_no"] == "ZH9494"


# ---------- 轮询触发语义（含防重、趋势、日志） ----------


def test_http_secondary_source_and_failover_chain(monkeypatch):
    """第二数据源 HTTP 适配器 + Failover：主源失败自动切到备源，主源成功不调用备源。"""
    import httpx
    from app.services.flight_fees import FlightFeeRule

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={
                "flights": [
                    {
                        "flight_no": "MF8101",
                        "airline": "厦航",
                        "direct": True,
                        "departTime": "2027-02-14 19:20:00",
                        "ticket_price": 500,
                        "seats": 3,
                        "cabinClass": "经济舱",
                        "booking_url": "https://example.com/book/MF8101",
                    },
                    {"flight_no": "", "price": 100},
                    {"flight_no": "MF9999", "price": 0},
                ]
            },
        )

    http = httpx.Client(transport=httpx.MockTransport(handler))
    secondary = HttpFlightSource(
        "backup",
        "http://backup.example/flights",
        token="secret-token",
        fee_rule=FlightFeeRule(include_fees=True, airport_fee=50, fuel_short=80, fuel_long=150),
        http=http,
    )

    class Primary:
        name = "primary"

        def __init__(self, result):
            self.result = result
            self.calls = 0

        def search_flights(self, origin, dest, date):
            self.calls += 1
            return self.result

    # 主源失败 → 切到备源；备源解析并计算含税估算价
    primary_fail = Primary(None)
    chain = FailoverFlightSource([primary_fail, secondary])
    flights = chain.search_flights("福州", "成都", "2027-02-14")
    assert flights is not None and len(flights) == 1
    flight = flights[0]
    assert flight["flight_no"] == "MF8101"
    assert flight["journey_type"] == "直达"
    assert flight["depart_time"] == "19:20"
    assert flight["ticket_price"] == 500
    assert flight["airport_fee"] == 50
    assert flight["fuel_surcharge"] == 150  # 福州-成都 > 800km
    assert flight["price"] == 700
    assert flight["booking_url"].endswith("MF8101")
    assert chain.stats()["fallback_count"] == 1
    assert chain.stats()["last_source"] == "backup"
    assert requests[-1].headers["Authorization"] == "Bearer secret-token"
    assert requests[-1].url.params["origin"] == "福州"

    # 主源成功 → 不调用备源
    primary_ok = Primary([{"flight_no": "ZH1", "price": 600, "journey_type": "直达"}])
    chain2 = FailoverFlightSource([primary_ok, secondary])
    calls_before = len(requests)
    assert chain2.search_flights("福州", "成都", "2027-02-14")[0]["flight_no"] == "ZH1"
    assert len(requests) == calls_before
    assert chain2.stats()["fallback_count"] == 0
    assert chain2.stats()["last_source"] == "primary"

    # 全部失败 → None；备源 HTTP 异常也安全降级
    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="down")

    broken_secondary = HttpFlightSource(
        "backup",
        "http://backup.example/flights",
        http=httpx.Client(transport=httpx.MockTransport(broken)),
    )
    all_fail = FailoverFlightSource([Primary(None), broken_secondary])
    assert all_fail.search_flights("福州", "成都", "2027-02-14") is None


def test_runtime_wires_secondary_source_chain(session_factory):
    from app.config import Settings
    from app.runtime import build_runtime

    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        real_flight_enabled=True,
        flight_secondary_source_enabled=True,
        flight_secondary_source_url="http://backup.example/flights",
        flight_secondary_source_name="backup",
    )
    runtime = build_runtime(session_factory, settings=settings)
    assert runtime.real_flight_poller is not None
    source = runtime.real_flight_poller._source
    assert isinstance(source, FailoverFlightSource)
    assert source.stats()["sources"] == ["flyai", "backup"]


def test_poll_emits_event_for_in_budget_flight(session_factory, bus):
    """首次巡检：预算内航班 → 立即触发事件（payload 带预订链接与竞品）。"""
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960), _flight("CA2766", 1050)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["queries"] == 1
    assert stats["events"] == 1
    assert source.calls == [("福州", "成都", "2027-02-14")]

    payload = received[0]["payload"]
    assert payload["flight_no"] == "ZH9494"
    assert payload["price"] == 960
    assert payload["route"] == "福州-成都"
    assert payload["source_type"] == "real"
    assert payload["checked_at"]  # HH:MM
    assert payload["booking_url"].startswith("https://")
    assert [c["flight_no"] for c in payload["competitors"]] == ["CA2766"]

    with session_factory() as session:
        assert session.scalars(select(MonitorEvent)).one().event_id == received[0]["event_id"]
        assert session.get(DelegationOrder, order_id).status is OrderStatus.TRIGGERED


def test_concurrent_poll_once_is_serialized(session_factory, bus):
    """后台定时巡检与手动「立即巡检」并发触发：互斥串行，不会并发重复查询/重复写日志。"""
    import threading
    import time

    MonitorEngine(session_factory, bus)
    _watching_order_id(session_factory, budget=400)  # 预算内无航班 → 订单保持 WATCHING
    entered = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, str, str]] = []

    class SlowSource:
        def search_flights(self, origin, dest, date):
            calls.append((origin, dest, date))
            entered.set()
            release.wait(3)
            return [_flight("ZH9494", 500)]  # 超预算：不触发，保证第二次也能查到

    poller = RealFlightPoller(session_factory, bus, SlowSource())
    results: list[dict] = []

    def run() -> None:
        results.append(poller.poll_once())

    first = threading.Thread(target=run)
    first.start()
    assert entered.wait(2)
    second = threading.Thread(target=run)
    second.start()
    time.sleep(0.15)
    assert len(calls) == 1  # 第二次调用被锁挡在查询之外
    release.set()
    first.join(4)
    second.join(4)

    assert len(results) == 2 and len(calls) == 2
    with session_factory() as session:
        logs = session.scalars(select(FlightPollLog)).all()
        assert len(logs) == 2  # 两次各记一条，没有并发重复写入


def test_poll_counts_failures_when_source_unavailable(session_factory, bus):
    """数据源失败：静默记 failed，不影响任何状态。"""

    class FailingSource:
        def search_flights(self, origin, dest, date):
            return None

    order_id = _watching_order_id(session_factory)
    poller = RealFlightPoller(session_factory, bus, FailingSource())

    stats = poller.poll_once()

    assert stats == {"queries": 1, "events": 0, "failed": 1, "directs": 0}
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING
        log = session.scalars(select(FlightPollLog)).one()
        assert log.failed is True


def test_poll_skips_over_budget_flights(session_factory, bus):
    """价格超预算：不值得打扰（规则层面之前就过滤）。"""
    _watching_order_id(session_factory, budget=800)
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("ZH9494", 1280)]})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    assert poller.poll_once()["events"] == 0
    assert received == []


def test_per_order_budget_decided_independently(session_factory, bus):
    """多张蹲守单同航线：各按自己的预算决策，互不牵连（¥960 只触发预算 ¥1000 的单）。"""
    MonitorEngine(session_factory, bus)
    small_id = _watching_order_id(session_factory, budget=700)
    big_id = _watching_order_id(session_factory, budget=1000)
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]})
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["events"] == 1
    with session_factory() as session:
        assert session.get(DelegationOrder, big_id).status is OrderStatus.TRIGGERED
        assert session.get(DelegationOrder, small_id).status is OrderStatus.WATCHING


def test_same_price_not_repeated_for_same_order(session_factory, bus):
    """同单同价不重复打扰：卡片释放回蹲后同价不再发卡，真降价才再通知（防重持久化在订单上）。"""
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory)
    flights = [_flight("ZH9494", 960)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    assert len(received) == 1
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.last_notified_price == 960

    # 模拟卡片被拒绝/超时释放 → 订单回蹲守（新建 poller 模拟“重启”，防重仍生效）
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
    poller2 = RealFlightPoller(session_factory, bus, source)

    poller2.poll_once()  # 同价：不打扰
    assert len(received) == 1
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING

    flights[0]["price"] = 720  # 真降价：重新通知
    poller2.poll_once()
    assert len(received) == 2
    assert received[1]["payload"]["price"] == 720


def test_rejected_card_not_replaced_by_pricier_flight(session_factory, bus):
    """拒绝/超时后出现更贵的其它航班：不算新机会，不打扰。"""
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory, budget=1200)
    flights = [_flight("ZH9494", 960), _flight("CA2766", 1050)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()  # 预算内最便宜 ZH9494 ¥960
    assert len(received) == 1
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING

    flights.pop(0)  # ZH9494 没了，只剩更贵的 CA2766 ¥1050
    poller.poll_once()
    assert len(received) == 1  # 1050 ≥ 已通知价 960 → 不推

    flights[0]["price"] = 900  # 真正更便宜的新低价 → 再推
    poller.poll_once()
    assert len(received) == 2
    assert received[1]["payload"]["price"] == 900


def test_new_order_not_starved_by_other_orders_notification(session_factory, bus):
    """防重按委托单维度：旧单通知过同价，新单仍能收到属于自己的一张卡。"""
    MonitorEngine(session_factory, bus)
    first_id = _watching_order_id(session_factory)
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]})
    poller = RealFlightPoller(session_factory, bus, source)

    assert poller.poll_once()["events"] == 1
    with session_factory.begin() as session:
        session.get(DelegationOrder, first_id).status = OrderStatus.CANCELLED

    second_id = _watching_order_id(session_factory)
    stats = poller.poll_once()

    assert stats["events"] == 1
    with session_factory() as session:
        card = session.scalars(
            select(DecisionCard).where(DecisionCard.order_id == second_id)
        ).one()
        assert card.status is CardStatus.PENDING


def test_price_trend_reasons_on_price_drop(session_factory, bus):
    """价格记忆：第二次降价通知带“比上次通知便宜 / 打破近 7 天最低”的大白话理由。"""
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(session_factory)
    flights = [_flight("ZH9494", 960)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING

    flights[0]["price"] = 720
    poller.poll_once()

    with session_factory() as session:
        cards = session.scalars(select(DecisionCard).order_by(DecisionCard.id)).all()
        assert len(cards) == 2
        joined = " ".join(cards[1].reasons)
        assert "比上次通知便宜 ¥240" in joined
        assert "打破了近 7 天最低" in joined


def test_snapshots_and_poll_logs_recorded(session_factory, bus):
    """行情记忆与工作留痕：快照记直飞最低价；巡检日志记直达数/最低价/命中数。"""
    MonitorEngine(session_factory, bus)
    _watching_order_id(session_factory, budget=2000)
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("ZH9494", 960),
                _flight("CA2766", 1050),
            ]
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()
    assert stats["events"] == 1

    with session_factory() as session:
        snap = session.scalars(select(FlightPriceSnapshot)).one()
        assert snap.route == "福州-成都"
        assert snap.date == "2027-02-14"
        assert snap.min_price == 960
        assert snap.flight_no == "ZH9494"

        log = session.scalars(select(FlightPollLog)).one()
        assert log.route == "福州-成都"
        assert log.query_date == "2027-02-14"
        assert log.directs == 2
        assert log.min_price == 960
        assert log.hits == 1
        assert log.failed is False


# ---------- 出行偏好 / 日期窗口 / 往返 ----------


def test_date_window_queries_each_day_and_picks_cheapest(session_factory, bus):
    """灵活日期：窗口内每天各查一次，取窗口内最便宜那天；卡片标题带日期。"""
    MonitorEngine(session_factory, bus)
    _watching_order_id(
        session_factory,
        budget=900,
        conditions={
            "route": "福州-成都",
            "date_start": "2027-02-14",
            "date_end": "2027-02-16",
        },
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("MU1001", 880)],
            ("福州", "成都", "2027-02-15"): [_flight("MU1002", 620)],
            ("福州", "成都", "2027-02-16"): [_flight("MU1003", 700)],
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["queries"] == 3
    assert set(source.calls) == {
        ("福州", "成都", "2027-02-14"),
        ("福州", "成都", "2027-02-15"),
        ("福州", "成都", "2027-02-16"),
    }
    assert stats["events"] == 1
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.price == 620
        assert "2月15日" in card.title
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["date"] == "2027-02-15"


def test_preferences_filter_flights(session_factory, bus):
    """出行偏好：只要直飞 + 经济舱 + 晚班 → 中转/商务舱/早班都被过滤。"""
    MonitorEngine(session_factory, bus)
    _watching_order_id(
        session_factory,
        budget=2000,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "direct_only": "true",
            "cabin": "economy",
            "time_pref": "晚",
        },
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("TR0001", 300, journey="中转", depart="20:00"),
                _flight("BI0001", 400, cabin="商务舱", depart="21:00"),
                _flight("AM0001", 450, depart="07:40"),
                _flight("OK0001", 780, depart="20:30"),
            ]
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["events"] == 1
    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "OK0001"


def test_window_queries_run_in_parallel(session_factory, bus):
    """性能：窗口 4 天查询并发执行——串行至少 4×0.25s，实测应接近 1×0.25s。"""
    import time as _time

    _watching_order_id(
        session_factory,
        budget=900,
        conditions={
            "route": "福州-成都",
            "date_start": "2027-02-14",
            "date_end": "2027-02-17",
        },
    )

    class SlowSource:
        def search_flights(self, origin, dest, date):
            _time.sleep(0.25)
            return [_flight("MU1001", 800)]

    poller = RealFlightPoller(session_factory, bus, SlowSource())
    started = _time.perf_counter()
    stats = poller.poll_once()
    elapsed = _time.perf_counter() - started

    assert stats["queries"] == 4
    assert elapsed < 0.7  # 串行需要 ≥1.0s；4 路并发约 0.25s（留足余量防抖动）


def test_flight_no_pref_filters_to_named_flights(session_factory, bus):
    """指定航班号（可多个）：只盯指定航班。"""
    MonitorEngine(session_factory, bus)
    _watching_order_id(
        session_factory,
        budget=2000,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "flight_no": "MU5108,MU5209",
        },
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("OTHER1", 500),
                _flight("MU5209", 700),
            ]
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()

    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "MU5209"


def test_airline_pref_filters(session_factory, bus):
    MonitorEngine(session_factory, bus)
    _watching_order_id(
        session_factory,
        budget=2000,
        conditions={"route": "福州-成都", "date": "2027-02-14", "airline": "国航"},
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("MU1111", 500, airline="东航"),
                _flight("CA1111", 800, airline="国航"),
            ]
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    with session_factory() as session:
        payload = session.scalars(select(MonitorEvent)).one().payload
        assert payload["flight_no"] == "CA1111"


def test_roundtrip_watches_both_legs(session_factory, bus):
    """往返联程：去程、回程各盯一程；卡片标题标明去程/回程与日期。"""
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(
        session_factory,
        budget=1000,
        quantity=1,
        target="福州-成都 往返",
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "round_trip": "1",
            "back_route": "成都-福州",
            "back_date": "2027-02-21",
        },
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("OUT001", 800)],
            ("成都", "福州", "2027-02-21"): [_flight("BACK01", 650)],
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()
    assert stats["queries"] == 2
    assert stats["events"] == 1  # 去程先触发；回程等这一程处理完再提醒
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert "去程" in card.title and "2月14日" in card.title
        assert session.get(DelegationOrder, order_id).status is OrderStatus.TRIGGERED

    # 模拟去程卡片拒绝 → 回蹲守 → 下一轮提醒回程
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING
    poller.poll_once()
    with session_factory() as session:
        cards = session.scalars(select(DecisionCard).order_by(DecisionCard.id)).all()
        assert len(cards) == 2
        assert "回程" in cards[1].title and "2月21日" in cards[1].title
        assert cards[1].price == 650


# ---------- 官方链接付款闭环 ----------


@pytest.fixture()
def ticket(session_factory, bus):
    from app.mock import MockTicketService

    return MockTicketService(session_factory, bus)


@pytest.fixture()
def restaurant(session_factory, bus):
    from app.mock import MockRestaurantService

    return MockRestaurantService(session_factory, bus)


@pytest.fixture()
def flight(session_factory, bus):
    from app.mock import MockFlightService

    return MockFlightService(session_factory, bus)


@pytest.fixture()
def executor(session_factory, ticket, restaurant, flight) -> Executor:
    return Executor(
        session_factory,
        {
            OrderCategory.TICKET: ticket,
            OrderCategory.RESTAURANT: restaurant,
            OrderCategory.FLIGHT: flight,
        },
    )


def _triggered_real_card(session_factory, order_id: int, *, quantity: int = 2) -> int:
    """造一张由真实事件触发的待确认卡片（payload 带预订链接）。"""
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-real-0001",
            source="flight",
            channel="official",
            type="price_drop",
            payload={
                "flight_no": "ZH9494",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 960,
                "seats": 9,
                "depart_time": "18:50",
                "booking_url": "https://router.feizhu.com/zh9494",
            },
        )
        session.add(event)
        session.flush()
        session.add(
            DecisionCard(
                order_id=order_id,
                event_id=event.id,
                title="福州-成都：降价出现！",
                price=960,
                quantity=quantity,
                deadline_at=now_utc() + timedelta(minutes=15),
            )
        )
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        session.flush()
        return session.scalars(select(DecisionCard)).one().id


def test_confirm_real_card_enters_awaiting_payment(session_factory, executor):
    """真实卡确认：官方链接下单——AI 只锁价，订单进入「待付款」，不代付。"""
    order_id = _watching_order_id(session_factory, budget=1000)
    card_id = _triggered_real_card(session_factory, order_id)

    card, order, booking = executor.confirm_card(card_id)

    assert booking["mode"] == "booking_link"
    assert booking["url"].startswith("https://router.feizhu.com")
    assert booking["total_price"] == 1920
    assert card.status is CardStatus.CONFIRMED
    assert order.status is OrderStatus.AWAITING_PAYMENT
    assert order.payment_url == "https://router.feizhu.com/zh9494"
    assert order.payment_total == 1920
    assert order.payment_quantity == 2

    with session_factory() as session:
        locked = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.PRICE_LOCKED)
        ).one()
        assert locked.detail["mode"] == "booking_link"
        assert "不代付" in locked.detail["note"]


def test_payment_confirmed_marks_executed(session_factory, executor):
    """用户点“我已付款”：待付款 → 已订好（全量）。"""
    order_id = _watching_order_id(session_factory, budget=1000)
    card_id = _triggered_real_card(session_factory, order_id)
    executor.confirm_card(card_id)

    order, done = executor.confirm_payment(order_id)

    assert done is True
    assert order.status is OrderStatus.EXECUTED
    assert order.quantity == 0
    assert order.payment_url is None
    with session_factory() as session:
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.PAYMENT_CONFIRMED in actions


def test_payment_confirmed_partial_keeps_watching(session_factory, executor):
    """部分锁价：只锁定 1 张；付款确认后继续蹲守剩余 2 张。"""
    order_id = _watching_order_id(session_factory, budget=1000, quantity=3)
    card_id = _triggered_real_card(session_factory, order_id, quantity=1)
    executor.confirm_card(card_id)
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.AWAITING_PAYMENT

    order, done = executor.confirm_payment(order_id)

    assert done is False
    assert order.status is OrderStatus.WATCHING
    assert order.quantity == 2
    assert order.last_notified_price is None  # 继续蹲剩余：同价出现也会再提醒
    with session_factory() as session:
        updated = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.UPDATED)
        ).one()
        assert updated.detail["quantity_before"] == 3
        assert updated.detail["quantity_after"] == 2


def test_payment_abandon_returns_to_watching(session_factory, executor):
    """用户点“没付，继续盯”：待付款 → 回蹲守继续盯。"""
    order_id = _watching_order_id(session_factory, budget=1000)
    card_id = _triggered_real_card(session_factory, order_id)
    executor.confirm_card(card_id)

    order = executor.abandon_payment(order_id)

    assert order.status is OrderStatus.WATCHING
    assert order.payment_url is None
    with session_factory() as session:
        actions = [r.action for r in session.scalars(select(Receipt)).all()]
        assert ReceiptAction.PAYMENT_ABANDONED in actions


def test_payment_actions_require_awaiting_state(session_factory, executor):
    order_id = _watching_order_id(session_factory, budget=1000)
    with pytest.raises(ExecutionError):
        executor.confirm_payment(order_id)
    with pytest.raises(ExecutionError):
        executor.abandon_payment(order_id)
