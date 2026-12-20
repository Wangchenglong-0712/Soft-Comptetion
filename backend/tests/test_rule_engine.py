"""规则引擎测试：渠道/预算/数量/有效期四类规则。"""

from datetime import datetime

from app.engines.rule_engine import MatchLevel, RuleEngine
from factories import make_order

engine = RuleEngine(now_fn=lambda: datetime(2026, 12, 20, 12, 0))


def make_event(**overrides) -> dict:
    defaults = dict(
        source="ticket",
        channel="official",
        type="refund",
        payload={"target": "梵高光影艺术展", "date": "2026-12-26", "price": 180, "quantity": 2},
    )
    defaults.update(overrides)
    return defaults


def test_official_in_budget_full_match_passes():
    result = engine.evaluate(make_order(), make_event())
    assert result.passed
    assert result.match_level is MatchLevel.FULL
    assert any("官方渠道" in r for r in result.reasons)
    assert any("预算" in r for r in result.reasons)
    assert any("余票充足" in r for r in result.reasons)
    assert result.violations == []


def test_over_budget_official_rejected():
    event = make_event(payload={"target": "展", "date": "2026-12-26", "price": 450, "quantity": 2})
    result = engine.evaluate(make_order(), event)
    assert not result.passed
    assert any("预算" in v for v in result.violations)


def test_unofficial_channel_rejected():
    event = make_event(channel="unofficial", payload={"target": "展", "price": 450, "quantity": 2})
    result = engine.evaluate(make_order(), event)
    assert not result.passed
    assert any("渠道" in v for v in result.violations)


def test_expired_order_rejected():
    order = make_order(valid_until=datetime(2020, 1, 1))
    result = engine.evaluate(order, make_event())
    assert not result.passed
    assert any("有效期" in v for v in result.violations)


def test_partial_quantity_passes_with_partial_level():
    event = make_event(payload={"target": "展", "price": 180, "quantity": 1})
    result = engine.evaluate(make_order(), event)
    assert result.passed
    assert result.match_level is MatchLevel.PARTIAL
    assert any("仅剩" in r for r in result.reasons)


def test_zero_quantity_rejected():
    event = make_event(payload={"target": "展", "price": 180, "quantity": 0})
    result = engine.evaluate(make_order(), event)
    assert not result.passed
    assert any("无可售" in v or "没有可售" in v for v in result.violations)


def test_flight_time_pref_mismatch_rejected():
    """蹲晚班的用户遇到早班航班：时段不符，不打扰。"""
    from app.enums import OrderCategory

    order = make_order(category=OrderCategory.FLIGHT, quantity=2, budget_max=800)
    order.conditions = {"route": "福州-成都", "time_pref": "晚"}
    event = make_event(
        source="flight",
        type="price_drop",
        payload={
            "flight_no": "3U8962",
            "route": "福州-成都",
            "date": "2027-02-14",
            "depart_time": "07:40",
            "price": 750,
            "seats": 2,
        },
    )
    result = engine.evaluate(order, event)
    assert not result.passed
    assert any("时段不符" in v for v in result.violations)


def test_flight_time_pref_match_passes():
    from app.enums import OrderCategory

    order = make_order(category=OrderCategory.FLIGHT, quantity=2, budget_max=800)
    order.conditions = {"route": "福州-成都", "time_pref": "晚"}
    event = make_event(
        source="flight",
        type="price_drop",
        payload={
            "flight_no": "MU5108",
            "route": "福州-成都",
            "date": "2027-02-14",
            "depart_time": "21:00",
            "price": 780,
            "seats": 2,
        },
    )
    result = engine.evaluate(order, event)
    assert result.passed
    assert any("正是你要的晚班" in r for r in result.reasons)


def test_no_time_pref_skips_window_check():
    from app.enums import OrderCategory

    order = make_order(category=OrderCategory.FLIGHT, quantity=2, budget_max=800)
    order.conditions = {"route": "福州-成都"}  # 无偏好：任何时段都可以
    event = make_event(
        source="flight",
        type="price_drop",
        payload={
            "flight_no": "3U8962",
            "route": "福州-成都",
            "date": "2027-02-14",
            "depart_time": "07:40",
            "price": 750,
            "seats": 2,
        },
    )
    result = engine.evaluate(order, event)
    assert result.passed
    assert not any("时段" in r for r in result.reasons)


def test_restaurant_vacancy_full_match():
    from app.enums import OrderCategory

    order = make_order(category=OrderCategory.RESTAURANT, quantity=4, budget_max=None)
    event = make_event(
        source="restaurant",
        type="vacancy",
        payload={"restaurant": "海底捞·软件园店", "date": "2026-12-26", "seats": 4},
    )
    result = engine.evaluate(order, event)
    assert result.passed
    assert result.match_level is MatchLevel.FULL
    assert any("4 位" in r for r in result.reasons)
    # 无价格/无预算 → 不做预算判断
    assert not any("预算" in r for r in result.reasons)


def test_trend_reasons_written_in_plain_language():
    """价格记忆理由：比上次通知便宜 / 打破近 7 天最低。"""
    from app.enums import OrderCategory

    order = make_order(category=OrderCategory.FLIGHT, quantity=1, budget_max=900)
    order.conditions = {"route": "福州-成都", "date": "2027-02-14"}
    event = make_event(
        source="flight",
        type="price_drop",
        payload={
            "flight_no": "CA4230",
            "route": "福州-成都",
            "date": "2027-02-14",
            "depart_time": "22:00",
            "price": 250,
            "seats": 9,
            "trend": {"prev_price": 300, "hist_low": 280},
        },
    )
    result = engine.evaluate(order, event)
    assert result.passed
    assert any("比上次通知便宜 ¥50" in r for r in result.reasons)
    assert any("打破了近 7 天最低" in r for r in result.reasons)
