"""真实盯票测试：FlyAI 数据解析、轮询触发语义、链接下单模式。"""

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


def test_poll_uses_minimum_budget_of_orders(session_factory, bus):
    """多张蹲守单同目标：按最小预算过滤。"""
    _watching_flight_order(session_factory, budget=1000)
    _watching_flight_order(session_factory, budget=700)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    assert received == []  # 960 > 最小预算 700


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


def test_poll_does_not_repeat_at_same_price(session_factory, bus):
    """同价不重复通知：第二次巡检同价 → 不再发事件。"""
    _watching_flight_order(session_factory)
    source = FakeFlyAISource(
        {("福州", "成都", "2027-02-14"): [_flight("ZH9494", 960)]}
    )
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    poller.poll_once()
    assert len(received) == 1


def test_poll_emits_again_on_price_drop(session_factory, bus):
    """价格再降：重新通知（用户拒绝过同价卡，降价是新机会）。"""
    _watching_flight_order(session_factory)
    flights = [_flight("ZH9494", 960)]
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): flights})
    received: list[dict] = []
    bus.subscribe(received.append)
    poller = RealFlightPoller(session_factory, bus, source)

    poller.poll_once()
    flights[0]["price"] = 720  # 真实降价
    poller.poll_once()

    assert len(received) == 2
    assert received[1]["payload"]["price"] == 720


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
