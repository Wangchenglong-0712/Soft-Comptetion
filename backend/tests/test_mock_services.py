"""Mock 服务集群与演示注入器测试。"""

import pytest
from sqlalchemy import select

from app.enums import EventChannel, EventSource, EventType
from app.mock import (
    DemoInjector,
    MockFlightService,
    MockRestaurantService,
    MockScalperSource,
    MockSoldOutError,
    MockTicketService,
)
from app.models import MonitorEvent


@pytest.fixture()
def ticket(session_factory, bus) -> MockTicketService:
    return MockTicketService(session_factory, bus)


@pytest.fixture()
def restaurant(session_factory, bus) -> MockRestaurantService:
    return MockRestaurantService(session_factory, bus)


@pytest.fixture()
def flight(session_factory, bus) -> MockFlightService:
    return MockFlightService(session_factory, bus)


@pytest.fixture()
def scalper(session_factory, bus) -> MockScalperSource:
    return MockScalperSource(session_factory, bus)


@pytest.fixture()
def injector(ticket, restaurant, flight, scalper) -> DemoInjector:
    return DemoInjector(ticket, restaurant, flight, scalper)


def test_ticket_refund_persists_and_publishes(ticket, session_factory, bus):
    received: list[dict] = []
    bus.subscribe(received.append)

    event = ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    assert event["channel"] == "official"
    assert event["payload"]["price"] == 180
    assert received[-1]["event_id"] == event["event_id"]

    with session_factory() as session:
        row = session.scalars(select(MonitorEvent)).one()
        assert row.source is EventSource.TICKET
        assert row.type is EventType.REFUND
        assert row.payload["quantity"] == 2


def test_ticket_book_success_and_stock_decrement(ticket):
    ticket.emit_refund("展", "2026-12-26", price=180, quantity=3)

    first = ticket.book("展", "2026-12-26", 2)
    assert first.order_no.startswith("TK-")
    assert first.unit_price == 180
    assert first.total_price == 360

    second = ticket.book("展", "2026-12-26", 1)
    assert second.total_price == 180

    with pytest.raises(MockSoldOutError):
        ticket.book("展", "2026-12-26", 1)


def test_ticket_book_insufficient_raises_with_available(ticket):
    ticket.emit_refund("展", "2026-12-26", price=180, quantity=1)

    with pytest.raises(MockSoldOutError) as exc_info:
        ticket.book("展", "2026-12-26", 2)
    assert exc_info.value.requested == 2
    assert exc_info.value.available == 1


def test_restaurant_vacancy_and_booking(restaurant):
    restaurant.emit_vacancy("海底捞·软件园店", "2026-12-26", "19:00-20:30", seats=4)

    result = restaurant.book_table("海底捞·软件园店", "2026-12-26", "19:00-20:30", party_size=4)
    assert result.order_no.startswith("RS-")
    assert result.total_price == 0  # 留位无费用

    with pytest.raises(MockSoldOutError):
        restaurant.book_table("海底捞·软件园店", "2026-12-26", "19:00-20:30", party_size=1)


def test_flight_price_drop_and_booking(flight):
    flight.emit_price_drop("MU5108", "2027-02-14", price=780, seats=1)

    result = flight.book_flight("MU5108", "2027-02-14", 1)
    assert result.order_no.startswith("FL-")
    assert result.unit_price == 780

    with pytest.raises(MockSoldOutError):
        flight.book_flight("MU5108", "2027-02-14", 1)


def test_flight_event_can_carry_adcode(flight):
    event = flight.emit_price_drop("MU5209", "2026-12-22", price=780, seats=2, adcode="350100")
    assert event["payload"]["adcode"] == "350100"
    # 不传 adcode 时 payload 干净
    event2 = flight.emit_price_drop("MU5209", "2026-12-23", price=780, seats=2)
    assert "adcode" not in event2["payload"]


def test_current_prices_returns_route_competitors(flight):
    """同航线竞品看板：价格升序、排除自身、余 0 不展示。"""
    flight.emit_price_drop("MU5209", "2027-02-14", 820, 3, route="福州-成都", depart_time="19:30")
    flight.emit_price_drop("MU5108", "2027-02-14", 780, 2, route="福州-成都", depart_time="21:00")
    flight.emit_price_drop("3U8962", "2027-02-14", 900, 0, route="福州-成都")  # 售罄
    flight.emit_price_drop("CA1501", "2027-02-14", 700, 5, route="北京-上海")  # 不同航线

    prices = flight.current_prices("福州-成都", exclude="MU5108", limit=2)
    assert [p["flight_no"] for p in prices] == ["MU5209"]  # 售罄/别航线/自身都被排除
    assert prices[0]["price"] == 820
    assert prices[0]["depart_time"] == "19:30"


def test_set_price_is_silent(flight, bus):
    """静默挂价：只入看板不广播，不给用户制造拦截噪音。"""
    received: list[dict] = []
    bus.subscribe(received.append)

    flight.set_price("MU5209", "2027-02-14", 820, 3, route="福州-成都", depart_time="19:30")

    assert received == []  # 无事件发布
    assert flight.current_prices("福州-成都")[0]["flight_no"] == "MU5209"  # 看板可见


def test_scalper_has_no_booking_api(scalper):
    """合规红线：黄牛来源在本系统中没有任何预订入口。"""
    assert not hasattr(scalper, "book")
    assert not hasattr(scalper, "book_table")
    assert not hasattr(scalper, "book_flight")


def test_scalper_event_is_unofficial_and_persisted(scalper, session_factory):
    event = scalper.emit_offer("周六·梵高光影艺术展", "2026-12-26", price=450, quantity=2)

    assert event["channel"] == "unofficial"
    assert event["payload"]["source_desc"] == "黄牛群"

    with session_factory() as session:
        row = session.scalars(select(MonitorEvent)).one()
        assert row.channel is EventChannel.UNOFFICIAL
        assert row.source is EventSource.SCALPER


def test_demo_injector_script(injector, bus):
    """演示 §7 脚本四连注入：两条官方链路 + 一条降量 + 一条黄牛。"""
    received: list[dict] = []
    bus.subscribe(received.append)

    injector.inject_refund_exhibition()
    injector.inject_hotpot_vacancy()
    injector.inject_flight_one_left()
    injector.inject_scalper_high_price()

    assert len(received) == 4

    channels = {event["channel"] for event in received}
    assert channels == {"official", "unofficial"}

    unofficial = next(e for e in received if e["channel"] == "unofficial")
    assert unofficial["payload"]["price"] == 450

    flight_event = next(e for e in received if e["source"] == "flight")
    assert flight_event["payload"]["seats"] == 1  # "降价但只剩一张"
