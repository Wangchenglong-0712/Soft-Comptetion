"""自适应轮询测试：临近出发与高优先级委托按更短间隔巡检，手动刷新强制全量。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder
from app.services.clock import shanghai_now
from app.services.real_flight import RealFlightPoller

from factories import make_order
from test_real_flight import FakeFlyAISource


def _flight(flight_no: str, price: int = 900) -> dict:
    return {
        "flight_no": flight_no,
        "airline": "东航",
        "journey_type": "直达",
        "depart_time": "10:00",
        "date": "",
        "price": price,
        "seats": 5,
        "cabin_class": "经济舱",
        "duration_min": 150,
        "dep_airport": "A",
        "arr_airport": "B",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
    }


def _make_order(session_factory, *, route, date, **extra_conditions) -> int:
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target=route,
            conditions={"route": route, "date": date, **extra_conditions},
            quantity=1,
            budget_max=2000,
        )
        session.add(order)
        session.flush()
        return order.id


def test_adaptive_poller_polls_near_departure_and_high_priority_more_often(session_factory, bus):
    clock = {"now": datetime(2026, 12, 22, 10, 0)}
    near_date = (clock["now"].date() + timedelta(days=1)).isoformat()
    normal_id = _make_order(session_factory, route="北京-上海", date="2027-02-14")
    near_id = _make_order(session_factory, route="福州-成都", date=near_date)
    high_id = _make_order(session_factory, route="广州-深圳", date="2027-02-14", priority="high")

    source = FakeFlyAISource(
        {
            ("北京", "上海", "2027-02-14"): [_flight("CA1001")],
            ("福州", "成都", near_date): [_flight("MF2001")],
            ("广州", "深圳", "2027-02-14"): [_flight("CZ3001")],
        }
    )
    poller = RealFlightPoller(
        session_factory,
        bus,
        source,
        adaptive_polling=True,
        base_interval_seconds=1800,
        near_departure_days=3,
        near_departure_interval_seconds=300,
        high_priority_interval_seconds=600,
        now_fn=lambda: clock["now"],
    )

    with session_factory() as session:
        normal = session.get(DelegationOrder, normal_id)
        near = session.get(DelegationOrder, near_id)
        high = session.get(DelegationOrder, high_id)
        assert poller._effective_interval_seconds(normal, clock["now"]) == 1800
        assert poller._effective_interval_seconds(near, clock["now"]) == 300
        assert poller._effective_interval_seconds(high, clock["now"]) == 600

    # 首次全部巡检
    first = poller.poll_once()
    assert first["queries"] == 3
    assert len(source.calls) == 3
    assert poller._next_sleep_seconds(1800) == 300  # 取最短间隔

    # 301 秒后：只有临近出发的委托到期
    clock["now"] += timedelta(seconds=301)
    second = poller.poll_once()
    assert second["queries"] == 1
    assert second["skipped_not_due"] == 2
    assert source.calls[-1] == ("福州", "成都", near_date)

    # 再 +300 秒（共 601 秒）：高优先级 + 临近出发到期，普通委托仍跳过
    clock["now"] += timedelta(seconds=300)
    third = poller.poll_once()
    assert third["queries"] == 2
    assert third["skipped_not_due"] == 1
    tail = source.calls[-2:]
    assert ("广州", "深圳", "2027-02-14") in tail
    assert ("福州", "成都", near_date) in tail

    # 到 1801 秒：普通委托也到期，全部巡检
    clock["now"] = datetime(2026, 12, 22, 10, 0) + timedelta(seconds=1801)
    fourth = poller.poll_once()
    assert fourth["queries"] == 3
    assert fourth.get("skipped_not_due") is None

    # 手动刷新 force_poll 不受调度限制：下一秒也全部立即巡检
    clock["now"] += timedelta(seconds=1)
    forced = poller.force_poll()
    assert forced["queries"] == 3


def test_adaptive_schedule_skips_awaiting_payment_wait_and_cleans_state(session_factory, bus):
    clock = {"now": datetime(2026, 12, 22, 10, 0)}
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.AWAITING_PAYMENT,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=2000,
        )
        order.payment_url = "https://router.feizhu.com/x"
        order.payment_deadline_at = clock["now"] + timedelta(minutes=30)
        session.add(order)
        session.flush()
        order_id = order.id
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("MF1")]})
    poller = RealFlightPoller(
        session_factory,
        bus,
        source,
        adaptive_polling=True,
        base_interval_seconds=1800,
        high_priority_interval_seconds=600,
        now_fn=lambda: clock["now"],
    )
    with session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        # 待付款期间按高优先级间隔（600s）持续监测
        assert poller._effective_interval_seconds(order, clock["now"]) == 600
    poller.poll_once()
    clock["now"] += timedelta(seconds=601)
    stats = poller.poll_once()
    assert stats["queries"] == 1
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.CANCELLED
    # 订单结束后调度状态会被清理
    poller.poll_once()
    assert order_id not in poller._last_polled


def test_adaptive_schedule_persists_across_poller_restart(session_factory, bus):
    """重启（新 poller 实例）后仍从数据库读取 last_polled_at，不因内存丢失立即重复巡检。"""
    clock = {"now": datetime(2026, 12, 22, 10, 0)}
    order_id = _make_order(session_factory, route="北京-上海", date="2027-02-14")
    source = FakeFlyAISource({("北京", "上海", "2027-02-14"): [_flight("CA1001")]})
    kwargs = dict(
        adaptive_polling=True,
        base_interval_seconds=1800,
        now_fn=lambda: clock["now"],
    )
    first_poller = RealFlightPoller(session_factory, bus, source, **kwargs)
    first = first_poller.poll_once()
    assert first["queries"] == 1
    with session_factory() as session:
        from app.models import OrderSchedulerState

        state = session.get(OrderSchedulerState, order_id)
        assert state is not None and state.last_polled_at == clock["now"]

    # 模拟进程重启：新实例内存为空，但数据库记录了上次巡检时间
    clock["now"] += timedelta(seconds=10)
    restarted = RealFlightPoller(session_factory, bus, source, **kwargs)
    second = restarted.poll_once()
    assert second["queries"] == 0
    assert second["skipped_not_due"] == 1
    assert len(source.calls) == 1

    # 到期后恢复巡检；订单取消后全量巡检清理持久化状态
    clock["now"] += timedelta(seconds=1800)
    third = restarted.poll_once()
    assert third["queries"] == 1
    with session_factory.begin() as session:
        session.get(DelegationOrder, order_id).status = OrderStatus.CANCELLED
    restarted.poll_once()
    with session_factory() as session:
        from app.models import OrderSchedulerState

        assert session.get(OrderSchedulerState, order_id) is None


def test_api_validates_priority_condition(client):
    base = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
        "user_id": "u_demo",
    }
    for value in ("high", "normal"):
        resp = client.post(
            "/api/orders",
            json={
                **base,
                "user_id": f"u_{value}",
                "conditions": {**base["conditions"], "priority": value},
            },
        )
        assert resp.status_code == 200, resp.text
    bad = client.post(
        "/api/orders",
        json={**base, "conditions": {**base["conditions"], "priority": "urgent"}},
    )
    assert bad.status_code == 422
