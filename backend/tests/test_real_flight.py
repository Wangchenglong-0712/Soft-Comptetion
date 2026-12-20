"""真实盯票测试：FlyAI 数据解析、轮询触发语义、链接下单模式。"""

import json
import subprocess
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.engines.executor import Executor
from app.enums import OrderCategory, OrderStatus, ReceiptAction
from app.models import DelegationOrder, DecisionCard, MonitorEvent, Receipt
from app.services.clock import now_utc
from app.services.real_flight import FlyAISource, RealFlightPoller

from factories import make_event, make_order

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
                                "depDateTime": "2027-02-14 23:15:00",
                                "marketingTransportName": "奥凯",
                                "marketingTransportNo": "BK3014",
                                "quantity": "9",
                                "transportType": "飞机",
                            },
                            {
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
    """数据源桩：可编程返回航班列表。"""

    def __init__(self, flights_by_query: dict[tuple[str, str, str], list[dict]]) -> None:
        self._data = flights_by_query
        self.calls: list[tuple[str, str, str]] = []

    def search_flights(self, origin: str, dest: str, date: str) -> list[dict] | None:
        self.calls.append((origin, dest, date))
        return self._data.get((origin, dest, date))


def _flight(flight_no: str, price: int, seats: int = 9, depart: str = "18:50") -> dict:
    return {
        "flight_no": flight_no,
        "airline": "深航",
        "journey_type": "直达",
        "depart_time": depart,
        "date": "2027-02-14",
        "price": price,
        "seats": seats,
        "duration_min": 185,
        "dep_airport": "泉州晋江国际机场",
        "arr_airport": "天府机场",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
    }


def _watching_flight_order(session_factory, *, budget: int | None = 1000) -> DelegationOrder:
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            target="福州-成都",
            quantity=2,
            budget_max=budget,
        )
        order.status = OrderStatus.WATCHING
        order.conditions = {"route": "福州-成都", "date": "2027-02-14"}
        session.add(order)
        session.flush()
        return order.id


# ---------- FlyAI 输出解析 ----------


def test_flyai_parse_extracts_structured_flights():
    flights = [FlyAISource._parse_item(item, "2027-02-14") for item in FLYAI_SAMPLE["data"]["itemList"]]
    flights = [f for f in flights if f]

    direct = flights[0]
    assert direct["flight_no"] == "ZH9494"
    assert direct["price"] == 960
    assert direct["seats"] == 9
    assert direct["depart_time"] == "18:50"
    assert direct["journey_type"] == "直达"
    assert direct["booking_url"].startswith("https://router.feizhu.com")

    transfer = flights[1]
    assert transfer["journey_type"] == "中转"
    assert transfer["price"] == 576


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


# ---------- 轮询触发语义 ----------


def test_poll_emits_event_for_in_budget_flight(session_factory, bus):
    """首次巡检：预算内直达航班 → 立即触发事件（payload 带预订链接与竞品）。"""
    from app.engines.monitor_engine import MonitorEngine

    monitor = MonitorEngine(session_factory, bus)  # 真实链路：事件 → 引擎 → 状态变更
    order_id = _watching_flight_order(session_factory)
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("ZH9494", 960),
                _flight("CA2766", 1050),
            ]
        }
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["queries"] == 1
    assert stats["events"] == 1
    assert source.calls == [("福州", "成都", "2027-02-14")]

    event = received[0]
    payload = event["payload"]
    assert payload["flight_no"] == "ZH9494"
    assert payload["price"] == 960
    assert payload["route"] == "福州-成都"
    assert payload["source_type"] == "real"
    assert payload["booking_url"].startswith("https://")
    assert [c["flight_no"] for c in payload["competitors"]] == ["CA2766"]

    with session_factory() as session:
        assert session.scalars(select(MonitorEvent)).one().event_id == event["event_id"]
        assert session.get(DelegationOrder, order_id).status is OrderStatus.TRIGGERED


def test_poll_counts_failures_when_source_unavailable(session_factory, bus):
    """数据源失败：静默记 failed，不影响任何状态。"""

    class FailingSource:
        def search_flights(self, origin, dest, date):
            return None

    order_id = _watching_flight_order(session_factory)
    poller = RealFlightPoller(session_factory, bus, FailingSource())

    stats = poller.poll_once()

    assert stats == {"queries": 1, "events": 0, "failed": 1, "directs": 0}
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING


def test_poll_skips_over_budget_flights(session_factory, bus):
    """价格超预算：不值得打扰（规则层面之前就过滤）。"""
    _watching_flight_order(session_factory, budget=800)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 1280)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()
    assert stats["events"] == 0
    assert received == []


def test_per_order_budget_decided_independently(session_factory, bus):
    """多张蹲守单同航线：各按自己的预算决策，互不牵连（¥960 只触发预算 ¥1000 的单）。"""
    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(session_factory, bus)
    small_id = _watching_flight_order(session_factory, budget=700)
    big_id = _watching_flight_order(session_factory, budget=1000)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    stats = poller.poll_once()

    assert stats["events"] == 1
    assert len(received) == 1
    with session_factory() as session:
        assert session.get(DelegationOrder, big_id).status is OrderStatus.TRIGGERED
        assert session.get(DelegationOrder, small_id).status is OrderStatus.WATCHING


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


def test_same_price_not_repeated_for_same_order(session_factory, bus):
    """同单同价不重复打扰：卡片释放回蹲后同价不再发卡，真降价才再通知。"""
    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(session_factory, bus)
    order_id = _watching_flight_order(session_factory)
    flights = [_flight("ZH9494", 960)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    assert len(received) == 1

    # 模拟卡片被拒绝/超时释放 → 订单回蹲守
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.WATCHING

    poller.poll_once()  # 同价：不打扰
    assert len(received) == 1
    with session_factory() as session:
        assert session.get(DelegationOrder, order_id).status is OrderStatus.WATCHING

    flights[0]["price"] = 720  # 真降价：重新通知
    poller.poll_once()
    assert len(received) == 2
    assert received[1]["payload"]["price"] == 720


def test_rejected_card_not_replaced_by_pricier_flight(session_factory, bus):
    """拒绝/超时后出现更贵的其它航班：不算新机会，不打扰。"""
    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(session_factory, bus)
    order_id = _watching_flight_order(session_factory, budget=1200)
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
    from app.enums import CardStatus
    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(session_factory, bus)
    first_id = _watching_flight_order(session_factory)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]}
    )
    poller = RealFlightPoller(session_factory, bus, source)

    assert poller.poll_once()["events"] == 1
    # 旧单退出蹲守（用户取消 / 已成交）
    with session_factory.begin() as session:
        session.get(DelegationOrder, first_id).status = OrderStatus.CANCELLED

    second_id = _watching_flight_order(session_factory)
    stats = poller.poll_once()

    assert stats["events"] == 1
    with session_factory() as session:
        card = session.scalars(
            select(DecisionCard).where(DecisionCard.order_id == second_id)
        ).one()
        assert card.status is CardStatus.PENDING


# ---------- 官方链接下单模式 ----------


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


def _triggered_real_card(session_factory, order_id: int) -> int:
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
                title="MU5108 福州-成都：降价出现！",
                price=960,
                quantity=2,
                deadline_at=now_utc() + timedelta(minutes=15),
            )
        )
        session.get(DelegationOrder, order_id).status = OrderStatus.TRIGGERED
        session.flush()
        card_id = session.scalars(select(DecisionCard)).one().id
    return card_id


def test_confirm_real_card_returns_booking_link(session_factory, executor):
    """真实卡确认：官方链接下单模式——AI 不代付，回执带支付链接。"""
    order_id = _watching_flight_order(session_factory, budget=1000)
    card_id = _triggered_real_card(session_factory, order_id)

    card, order, booking = executor.confirm_card(card_id)

    assert booking["mode"] == "booking_link"
    assert booking["url"].startswith("https://router.feizhu.com")
    assert booking["total_price"] == 1920
    assert order.status is OrderStatus.EXECUTED

    with session_factory() as session:
        executed = session.scalars(
            select(Receipt).where(Receipt.action == ReceiptAction.EXECUTED)
        ).one()
        assert executed.detail["mode"] == "booking_link"
        assert "自助完成支付" in executed.detail["note"]


def test_confirm_real_card_partial_keeps_watching(session_factory, executor):
    """真实卡部分接受：只锁定 1 张，回蹲继续等第二张。"""
    order_id = _watching_flight_order(session_factory, budget=1000)
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).quantity = 3
    card_id = _triggered_real_card(session_factory, order_id)
    with session_factory.begin() as session:
        session.get(DecisionCard, card_id).quantity = 1  # 只锁 1 张

    card, order, booking = executor.confirm_card(card_id)

    assert order.status is OrderStatus.WATCHING
    assert order.quantity == 2
    assert booking["quantity"] == 1
