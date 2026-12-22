"""定向单订单刷新测试：只查本单、去抖复用、同单合并、等待超时后台完成回调。"""

from __future__ import annotations

import threading
import time
from datetime import timedelta

from sqlalchemy import select

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder, FlightPollLog
from app.services.clock import now_utc
from app.services.real_flight import RealFlightPoller
from tests.factories import make_order
from tests.test_real_flight import FakeFlyAISource, _flight


def _active_order(session_factory, route: str, date: str, budget: int = 2000) -> int:
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            target=route,
            status=OrderStatus.WATCHING,
            quantity=1,
            budget_max=budget,
            conditions={"route": route, "date": date},
        )
        session.add(order)
        session.flush()
        return order.id


def test_refresh_order_queries_only_target_and_debounces(session_factory, bus):
    order_a = _active_order(session_factory, "福州-成都", "2027-02-14")
    _active_order(session_factory, "上海-北京", "2027-02-15")
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [_flight("MU5108", 780)],
            ("上海", "北京", "2027-02-15"): [_flight("CA1502", 900)],
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)

    first = poller.refresh_order(order_a, wait_timeout=3, debounce_seconds=60)
    assert first["targeted"] is True
    assert first["status"] == "completed"
    assert source.calls == [("福州", "成都", "2027-02-14")]
    assert first["queries"] == 1

    # 去抖窗口内复用上次结果，不再次调用上游
    second = poller.refresh_order(order_a, wait_timeout=3, debounce_seconds=60)
    assert second["debounced"] is True
    assert len(source.calls) == 1

    # 关闭去抖后可再次查询
    third = poller.refresh_order(order_a, wait_timeout=3, debounce_seconds=0)
    assert not third.get("debounced")
    assert len(source.calls) == 2
    with session_factory() as session:
        logs = session.scalars(select(FlightPollLog)).all()
        assert len(logs) == 2
        assert all(log.route == "福州-成都" for log in logs)


def test_refresh_order_timeout_returns_pending_and_completes_in_background(session_factory, bus):
    order_id = _active_order(session_factory, "福州-成都", "2027-02-14", budget=400)
    entered = threading.Event()
    release = threading.Event()
    calls: list[tuple[str, str, str]] = []

    class SlowSource:
        def search_flights(self, origin, dest, date):
            calls.append((origin, dest, date))
            entered.set()
            release.wait(3)
            return [_flight("MU5108", 900)]  # 超预算，保持 watching，不产生卡片

    completed: list[tuple[int, dict]] = []
    done = threading.Event()

    def on_complete(oid, result):
        completed.append((oid, result))
        done.set()

    poller = RealFlightPoller(
        session_factory,
        bus,
        SlowSource(),
        refresh_wait_seconds=0.05,
        refresh_debounce_seconds=5.0,
        on_refresh_complete=on_complete,
    )
    pending = poller.refresh_order(order_id)
    assert pending["pending"] is True
    assert pending["status"] == "accepted"
    assert entered.wait(2)

    # 同单进行中再次触发：合并到同一个后台查询，不新增上游调用
    waiter_result: list[dict] = []
    waiter = threading.Thread(
        target=lambda: waiter_result.append(
            poller.refresh_order(order_id, wait_timeout=5, debounce_seconds=0)
        )
    )
    waiter.start()
    time.sleep(0.05)
    assert len(calls) == 1
    release.set()
    waiter.join(5)
    assert waiter_result and waiter_result[0]["status"] == "completed"
    assert waiter_result[0].get("coalesced") is True
    assert len(calls) == 1
    assert done.wait(2)
    assert completed and completed[0][0] == order_id
    assert completed[0][1]["status"] == "completed"

    # 后台完成后结果进入缓存：去抖窗口内立即可复用
    cached = poller.refresh_order(order_id, wait_timeout=1, debounce_seconds=60)
    assert cached["debounced"] is True
    assert len(calls) == 1


def test_refresh_api_targets_single_order(client, runtime, session_factory):
    from app.services.real_flight import RealFlightPoller
    from tests.test_real_flight import FakeFlyAISource, _flight

    created = client.post(
        "/api/orders",
        json={
            "target": "福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-02-14"},
            "quantity": 1,
            "budget_max": 2000,
            "user_id": "u_demo",
            "valid_until": (now_utc() + timedelta(days=5)).isoformat() + "Z",
        },
    ).json()["order"]
    client.post(f"/api/orders/{created['id']}/activate")
    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("MU5108", 780)]})
    poller = RealFlightPoller(session_factory, runtime.bus, source, refresh_debounce_seconds=60)
    runtime.real_flight_poller = poller
    try:
        resp = client.post(f"/api/orders/{created['id']}/refresh")
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["targeted"] is True and body["pending"] is False
        assert body["stats"]["order_id"] == created["id"]
        assert body["stats"]["queries"] == 1
        again = client.post(f"/api/orders/{created['id']}/refresh").json()
        assert again["stats"]["debounced"] is True
        assert len(source.calls) == 1
    finally:
        runtime.real_flight_poller = None


def test_refresh_order_reports_busy_when_cross_process_lock_held(session_factory, bus):
    order_id = _active_order(session_factory, "福州-成都", "2027-02-14")

    class FakeLock:
        def hold(self, name, ttl_seconds=120):
            from contextlib import contextmanager

            @contextmanager
            def _hold():
                yield False

            return _hold()

    source = FakeFlyAISource({("福州", "成都", "2027-02-14"): [_flight("MU5108", 900)]})
    poller = RealFlightPoller(
        session_factory, bus, source, scheduler_lock=FakeLock(), refresh_debounce_seconds=0
    )
    result = poller.refresh_order(order_id, wait_timeout=2, debounce_seconds=0)
    assert result["skipped_locked"] is True
    assert result["status"] == "busy"
    assert source.calls == []
