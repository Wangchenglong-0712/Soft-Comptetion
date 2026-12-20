"""决策卡生成器测试。"""

from datetime import datetime

import pytest
from sqlalchemy import select

from app.engines.card_generator import CardGenerator
from app.engines.rule_engine import MatchLevel, RuleResult
from app.enums import CardStatus
from app.models import DelegationOrder, DecisionCard, MonitorEvent
from factories import make_event, make_order

NOW = datetime(2026, 12, 20, 12, 0)


class FakeWeatherClient:
    """天气桩：返回固定摘要。"""

    def forecast_brief(self, adcode: str, date_str) -> str:
        return "晴转多云 12~25°C"


class FakePriceBoard:
    """竞品价格看板桩。"""

    def current_prices(self, route: str, *, exclude=None, limit=2):
        return [
            {"flight_no": "MU5209", "date": "2027-02-14", "depart_time": "19:30", "price": 820, "seats": 3},
            {"flight_no": "3U8962", "date": "2027-02-14", "depart_time": "07:40", "price": 900, "seats": 5},
        ]


@pytest.fixture()
def gen() -> CardGenerator:
    return CardGenerator(now_fn=lambda: NOW)


def _persist(session_factory) -> tuple[int, int]:
    with session_factory() as session:
        order = make_order()
        event = make_event()
        session.add_all([order, event])
        session.commit()
        return order.id, event.id


def _event_dict(**payload_overrides) -> dict:
    payload = {
        "target": "周六·梵高光影艺术展",
        "date": "2026-12-26",
        "price": 180,
        "quantity": 2,
    }
    payload.update(payload_overrides)
    return {
        "event_id": "evt-test-0001",
        "source": "ticket",
        "channel": "official",
        "type": "refund",
        "payload": payload,
    }


def test_full_match_card_fields(session_factory, gen):
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=["来源: 官方渠道 ✓"])

    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, _event_dict(), result)

        assert card.id is not None
        assert card.title == "周六·梵高光影艺术展：退票出现！"
        assert card.price == 180
        assert card.quantity == 2
        assert card.deadline_at == datetime(2026, 12, 20, 12, 15)  # 15 分钟确认窗口
        assert card.status is CardStatus.PENDING
        assert card.reasons == ["来源: 官方渠道 ✓"]
        assert card.alternatives == ["周日场"]

    with session_factory() as session:
        assert len(session.scalars(select(DecisionCard)).all()) == 1


def test_partial_match_card_notes_one_left(session_factory, gen):
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(
        passed=True,
        match_level=MatchLevel.PARTIAL,
        reasons=["数量不足: 仅剩 1 张，需要 2 张（可部分接受）"],
    )

    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, _event_dict(quantity=1), result)

        assert "仅剩 1 张" in card.title
        assert card.quantity == 1
        # 替代方案首位是"部分接受"
        assert card.alternatives[0].startswith("部分接受")
        assert "周日场" in card.alternatives


def test_vacancy_card_title(session_factory, gen):
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    event = {
        "event_id": "evt-test-0001",
        "source": "restaurant",
        "channel": "official",
        "type": "vacancy",
        "payload": {"restaurant": "海底捞·软件园店", "date": "2026-12-26", "seats": 4},
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, event, result)
        assert "空位出现" in card.title
        assert card.price == 0  # 留位无费用
        assert card.quantity == 2  # 需求 2 人（余 4 位也只按需求挂卡，绝不超订）


def test_flight_card_carries_weather(session_factory):
    """机票事件带 adcode → 决策卡附带真实天气摘要。"""
    gen = CardGenerator(now_fn=lambda: NOW, weather_client=FakeWeatherClient())
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": "MU5209",
            "date": "2026-12-22",
            "price": 780,
            "seats": 2,
            "adcode": "350100",
        },
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, event, result)
        assert card.weather == "晴转多云 12~25°C"


def test_card_without_adcode_has_no_weather(session_factory, gen):
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {"flight_no": "MU5108", "date": "2027-02-14", "price": 780, "seats": 1},
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, event, result)
        assert card.weather is None


def test_flight_card_carries_competitor_prices(session_factory):
    """机票聚焦：决策卡自动附同航线竞品现价对比。"""
    gen = CardGenerator(now_fn=lambda: NOW, price_board=FakePriceBoard())
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": "MU5108",
            "route": "福州-成都",
            "date": "2027-02-14",
            "price": 780,
            "seats": 2,
        },
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, event, result)

    # 结构化竞品对比（不再拼字符串）
    assert [c["flight_no"] for c in card.comparisons] == ["MU5209", "3U8962"]
    assert card.comparisons[0]["price"] == 820
    assert card.comparisons[0]["depart_time"] == "19:30"
    assert card.comparisons[0]["diff"] == 820 - 780  # 比候选贵 ¥40
    assert card.comparisons[1]["diff"] == 900 - 780
    assert not any("对比" in a for a in card.alternatives)


def test_card_source_note_distinguishes_real_and_mock(session_factory, gen):
    """来源标注：真实巡检事件写“飞猪实时价 · HH:MM 查询”，Mock 写“演示数据”。"""
    order_id, event_row_id = _persist(session_factory)
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    real_event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": "MU5108", "route": "福州-成都", "date": "2027-02-14",
            "price": 780, "seats": 2, "source_type": "real", "checked_at": "21:05",
        },
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, real_event, result)
        assert card.source_note == "飞猪实时价 · 21:05 查询"

    mock_event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {"flight_no": "MU5108", "date": "2027-02-14", "price": 780, "seats": 2},
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, mock_event, result)
        assert card.source_note == "演示数据"


def test_card_quantity_capped_by_demand(session_factory, gen):
    """成交量 = min(余量, 需求)：余 5 张也只按用户需求的 2 张挂卡，绝不超买。"""
    order_id, event_row_id = _persist(session_factory)  # make_order 数量=2
    result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=[])

    event = {
        "event_id": "evt-test-0001",
        "source": "flight",
        "channel": "official",
        "type": "price_drop",
        "payload": {
            "flight_no": "MU5108",
            "route": "福州-成都",
            "date": "2027-02-14",
            "price": 780,
            "seats": 5,
        },
    }
    with session_factory.begin() as session:
        order = session.get(DelegationOrder, order_id)
        event_row = session.get(MonitorEvent, event_row_id)
        card = gen.generate(session, order, event_row, event, result)
        assert card.quantity == 2  # 需求 2 张，不是余量 5 张
