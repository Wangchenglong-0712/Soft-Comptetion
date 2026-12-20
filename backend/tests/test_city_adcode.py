"""真实巡检目的地 adcode 与天气增强测试。"""

from sqlalchemy import select

from app.engines.card_generator import CardGenerator
from app.engines.monitor_engine import MonitorEngine
from app.models import DecisionCard
from app.services.city_adcode import city_adcode, route_destination_adcode

from test_real_flight import FakeFlyAISource, _flight, _watching_order_id


def test_city_adcode_mapping_and_prefix_tolerance():
    assert city_adcode("成都") == "510100"
    assert city_adcode("成都天府") == "510100"  # 带机场后缀
    assert city_adcode(" 福州 ") == "350100"
    assert city_adcode("") is None and city_adcode(None) is None
    assert city_adcode("不存在的城市") is None
    assert route_destination_adcode("福州-成都") == "510100"
    assert route_destination_adcode("福州-成都天府") == "510100"
    assert route_destination_adcode("福州") is None
    assert route_destination_adcode(None) is None


def test_real_poll_event_carries_destination_adcode_for_weather(session_factory, bus):
    """真实巡检事件 payload 带目的地 adcode → 决策卡调用天气并按卡推送。"""

    class StubWeather:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str]] = []

        def forecast_brief(self, adcode: str, date_str: str | None) -> str:
            self.calls.append((adcode, str(date_str)))
            return "晴 8~18°C"

    weather = StubWeather()
    generator = CardGenerator(weather_client=weather)
    MonitorEngine(session_factory, bus, card_generator=generator)
    _watching_order_id(session_factory, budget=1000)
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("ZH9494", 500)]})
    from app.services.real_flight import RealFlightPoller

    stats = RealFlightPoller(session_factory, bus, source).poll_once()

    assert stats["events"] == 1
    assert weather.calls == [("510100", "2027-02-14")]
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.weather == "晴 8~18°C"
        assert card.source_note and "飞猪实时价" in card.source_note


def test_real_poll_event_without_known_city_skips_weather(session_factory, bus):
    class StubWeather:
        def __init__(self) -> None:
            self.calls: list[tuple[str, str | None]] = []

        def forecast_brief(self, adcode: str, date_str: str | None) -> str:
            self.calls.append((adcode, date_str))
            return "晴"

    weather = StubWeather()
    MonitorEngine(session_factory, bus, card_generator=CardGenerator(weather_client=weather))
    _watching_order_id(
        session_factory, target="测试城-未知城", conditions={"route": "测试城-未知城", "date": "2027-02-14"}
    )
    source = FakeFlyAISource({("测试城", "未知城", "2027-02-14"): [_flight("ZH9494", 500)]})
    from app.services.real_flight import RealFlightPoller

    stats = RealFlightPoller(session_factory, bus, source).poll_once()

    assert stats["events"] == 1
    assert weather.calls == []
    with session_factory() as session:
        assert session.scalars(select(DecisionCard)).one().weather is None
