"""监视引擎集成测试：事件流 → 匹配 → 决策卡 / 拦截回执（不 mock 引擎，全链路跑）。"""

from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.engines.monitor_engine import MonitorEngine
from app.engines.order_parser import ParsedOrderSpec
from app.enums import CardStatus, OrderCategory, OrderStatus, ReceiptAction
from app.mock import MockFlightService, MockRestaurantService, MockScalperSource, MockTicketService
from app.models import DelegationOrder, DecisionCard, Receipt
from app.services.clock import now_utc
from app.services.order_service import OrderService


@pytest.fixture()
def orders(session_factory) -> OrderService:
    return OrderService(session_factory)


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
def engine(session_factory, bus) -> MonitorEngine:
    return MonitorEngine(session_factory, bus)


def _ticket_spec(**overrides) -> ParsedOrderSpec:
    defaults = dict(
        target="梵高光影艺术展",
        category=OrderCategory.TICKET,
        conditions={"date": "2026-12-26"},
        quantity=2,
        budget_max=200,
        valid_until=now_utc() + timedelta(days=5),
        raw_text="帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效",
    )
    defaults.update(overrides)
    return ParsedOrderSpec(**defaults)


def _actions(session_factory) -> list[ReceiptAction]:
    with session_factory() as session:
        rows = session.scalars(select(Receipt).order_by(Receipt.id)).all()
        return [r.action for r in rows]


def test_refund_event_triggers_decision_card(session_factory, orders, ticket, engine):
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED

        card = session.scalars(select(DecisionCard)).one()
        assert card.order_id == order.id
        assert card.status is CardStatus.PENDING
        assert card.price == 180
        assert card.quantity == 2
        assert "退票出现" in card.title
        assert any("官方渠道" in r for r in card.reasons)
        assert any("预算" in r for r in card.reasons)

    assert _actions(session_factory) == [
        ReceiptAction.CREATED,
        ReceiptAction.ACTIVATED,
        ReceiptAction.MATCHED,
    ]


def test_second_event_while_triggered_is_ignored(session_factory, orders, ticket, engine):
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=170, quantity=2)

    with session_factory() as session:
        assert len(session.scalars(select(DecisionCard)).all()) == 1
    # 第二个事件不产生任何回执（订单已非蹲守状态，直接跳过）
    assert _actions(session_factory) == [
        ReceiptAction.CREATED,
        ReceiptAction.ACTIVATED,
        ReceiptAction.MATCHED,
    ]


def test_date_mismatch_is_silently_ignored(session_factory, orders, ticket, engine):
    spec = _ticket_spec(conditions={"date": "2026-12-27"})  # 蹲的是周日场
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []
    assert _actions(session_factory) == [ReceiptAction.CREATED, ReceiptAction.ACTIVATED]


def test_scalper_event_is_blocked_without_disturbing(session_factory, orders, scalper, engine):
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    scalper.emit_offer("周六·梵高光影艺术展", "2026-12-26", price=450, quantity=2)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.WATCHING  # 不打扰：状态不动
        assert session.scalars(select(DecisionCard)).all() == []  # 无决策卡

        blocked = session.scalars(
            select(Receipt).order_by(Receipt.id.desc()).limit(1)
        ).first()
    assert blocked.action is ReceiptAction.BLOCKED
    violations = blocked.detail["violations"]
    assert any("渠道" in v for v in violations)  # 非官方来源
    assert any("预算" in v for v in violations)  # ¥450 > ¥200


def test_scalper_blocked_while_waiting_for_confirmation(
    session_factory, orders, ticket, scalper, engine
):
    """决策卡等确认期间黄牛出现：拦截照常留痕，不打扰用户。"""
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    # 此时订单 TRIGGERED（等确认）

    scalper.emit_offer("周六·梵高光影艺术展", "2026-12-26", price=450, quantity=2)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED  # 状态不被黄牛事件影响
        blocked = session.scalars(
            select(Receipt).order_by(Receipt.id.desc()).limit(1)
        ).first()
    assert blocked.action is ReceiptAction.BLOCKED
    assert any("渠道" in v for v in blocked.detail["violations"])


def test_no_duplicate_card_while_triggered(session_factory, orders, ticket, engine):
    """等确认期间的第二个官方事件不重复触发卡片。"""
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=170, quantity=2)

    with session_factory() as session:
        assert len(session.scalars(select(DecisionCard)).all()) == 1


def test_flight_one_left_partial_card(session_factory, orders, flight, engine):
    spec = ParsedOrderSpec(
        target="MU5108",
        category=OrderCategory.FLIGHT,
        conditions={"flight_no": "MU5108", "date": "2027-02-14"},
        quantity=2,
        budget_max=800,
        valid_until=now_utc() + timedelta(days=60),
        raw_text="帮我蹲2月14日MU5108的机票，预算800，两张，出现先问我，2月13日前有效",
    )
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    flight.emit_price_drop("MU5108", "2027-02-14", price=780, seats=1)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED

        card = session.scalars(select(DecisionCard)).one()
        assert "仅剩 1 张" in card.title
        assert any("余票不多" in r for r in card.reasons)
        assert card.alternatives[0].startswith("部分接受")


def test_restaurant_vacancy_triggers_card(session_factory, orders, restaurant, engine):
    spec = ParsedOrderSpec(
        target="海底捞·软件园店",
        category=OrderCategory.RESTAURANT,
        conditions={"date": "2026-12-26"},
        quantity=4,
        valid_until=now_utc() + timedelta(days=5),
        raw_text="帮我蹲周六晚上海底捞·软件园店的空位，四个人，周五前有效",
    )
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    restaurant.emit_vacancy("海底捞·软件园店", "2026-12-26", "19:00-20:30", seats=4)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED
        card = session.scalars(select(DecisionCard)).one()
        assert "空位出现" in card.title
        assert card.quantity == 4


def test_two_users_same_target_both_triggered(session_factory, orders, ticket, engine):
    for user in ("u_alice", "u_bob"):
        order = orders.create_from_spec(_ticket_spec(), user_id=user)
        orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        watching = session.scalars(select(DelegationOrder)).all()
        assert all(o.status is OrderStatus.TRIGGERED for o in watching)
        assert len(session.scalars(select(DecisionCard)).all()) == 2


def test_target_matching_ignores_punctuation(session_factory, bus, orders, engine):
    """目标匹配对符号不敏感："海底捞软件园店"（LLM 去掉·）也能命中事件。"""
    from app.mock import MockRestaurantService

    spec = ParsedOrderSpec(
        target="海底捞软件园店",
        category=OrderCategory.RESTAURANT,
        conditions={"date": "2026-12-26"},
        quantity=4,
        valid_until=now_utc() + timedelta(days=5),
        raw_text="帮我蹲周六晚上海底捞的空位，四个人",
    )
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    restaurant = MockRestaurantService(session_factory, bus)
    restaurant.emit_vacancy("海底捞·软件园店", "2026-12-26", "19:00-20:30", seats=4)

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED
        card = session.scalars(select(DecisionCard)).one()
        assert "空位出现" in card.title


def test_flight_route_level_matching(session_factory, bus, orders, engine):
    """航线蹲守（无具体航班号）：任何同航线航班降价都命中。"""
    from app.mock import MockFlightService

    spec = ParsedOrderSpec(
        target="福州-成都",
        category=OrderCategory.FLIGHT,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
        quantity=1,
        budget_max=900,
        valid_until=now_utc() + timedelta(days=60),
        raw_text="帮我蹲2月14日福州飞成都的机票，预算900，一张",
    )
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    flight = MockFlightService(session_factory, bus)
    flight.emit_price_drop(
        "3U8962", "2027-02-14", 750, 2, route="福州-成都", depart_time="12:40"
    )

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.TRIGGERED
        card = session.scalars(select(DecisionCard)).one()
        assert "3U8962" not in card.title  # 标题用目标（航线）
        assert "降价出现" in card.title


def test_flight_route_mismatch_ignored(session_factory, bus, orders, engine):
    """航线不符（福州-成都 vs 北京-上海）：静默忽略。"""
    from app.mock import MockFlightService

    spec = ParsedOrderSpec(
        target="福州-成都",
        category=OrderCategory.FLIGHT,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
        quantity=1,
        budget_max=900,
        valid_until=now_utc() + timedelta(days=60),
        raw_text="帮我蹲2月14日福州飞成都的机票",
    )
    order = orders.create_from_spec(spec)
    orders.activate(order.id)

    flight = MockFlightService(session_factory, bus)
    flight.emit_price_drop(
        "CA1501", "2027-02-14", 750, 2, route="北京-上海", depart_time="09:00"
    )

    with session_factory() as session:
        row = session.get(DelegationOrder, order.id)
        assert row.status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []


def test_quiet_hours_suppress_card_but_keep_watching(session_factory, bus, orders, ticket):
    """免打扰时段（23:00–07:00）：不推卡、不改状态，继续蹲守。"""
    from datetime import datetime as dt

    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: dt(2026, 12, 20, 23, 30)
    )
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []


def test_quiet_hours_event_is_deferred_and_flushed_after_quiet(
    session_factory, bus, orders, ticket
):
    """免打扰时段不丢事件：暂存候选事件，时段结束后 flush 补发决策卡（且不重复发）。"""
    from datetime import datetime as dt

    from app.engines.monitor_engine import MonitorEngine

    clock = {"now": dt(2026, 12, 20, 23, 30)}
    engine = MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: clock["now"]
    )
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.WATCHING
        assert session.scalars(select(DecisionCard)).all() == []
    assert engine.deferred_count == 1

    # 仍在免打扰时段：flush 不生效，事件保留
    assert engine.flush_deferred() == 0
    assert engine.deferred_count == 1

    # 07:00 出免打扰：补发 → 生成决策卡并进入 TRIGGERED
    clock["now"] = dt(2026, 12, 21, 7, 0)
    assert engine.flush_deferred() == 1
    assert engine.deferred_count == 0
    with session_factory() as session:
        card = session.scalars(select(DecisionCard)).one()
        assert card.order_id == order.id and card.price == 180
        assert session.get(DelegationOrder, order.id).status is OrderStatus.TRIGGERED

    # 重复 flush 不会重复发卡
    assert engine.flush_deferred() == 0
    with session_factory() as session:
        assert len(session.scalars(select(DecisionCard)).all()) == 1


def test_deferred_events_cleared_on_demo_reset(session_factory, bus, orders, ticket):
    """演示重置清空暂存事件：旧现场事件不会在时段结束后误触发新委托单。"""
    from datetime import datetime as dt

    from app.engines.monitor_engine import MonitorEngine

    clock = {"now": dt(2026, 12, 20, 23, 30)}
    engine = MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: clock["now"]
    )
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)
    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)
    assert engine.deferred_count == 1

    engine.reset_deferred()
    assert engine.deferred_count == 0
    clock["now"] = dt(2026, 12, 21, 8, 0)
    assert engine.flush_deferred() == 0
    with session_factory() as session:
        assert session.scalars(select(DecisionCard)).all() == []
        assert session.get(DelegationOrder, order.id).status is OrderStatus.WATCHING


def test_quiet_hours_end_exclusive_allows_daytime(session_factory, bus, orders, ticket):
    """07:00 已出免打扰时段：正常推卡。"""
    from datetime import datetime as dt

    from app.engines.monitor_engine import MonitorEngine

    MonitorEngine(
        session_factory, bus, quiet_hours=(23, 7), local_now_fn=lambda: dt(2026, 12, 21, 7, 0)
    )
    order = orders.create_from_spec(_ticket_spec())
    orders.activate(order.id)

    ticket.emit_refund("周六·梵高光影艺术展", "2026-12-26", price=180, quantity=2)

    with session_factory() as session:
        assert session.get(DelegationOrder, order.id).status is OrderStatus.TRIGGERED
