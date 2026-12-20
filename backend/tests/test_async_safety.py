"""事件循环安全：会做同步网络/DB/子进程调用的路由必须是同步 def（FastAPI 放线程池）。"""

import inspect
import threading
from datetime import datetime

from app.api import cards, demo, flight, orders, receipts, users
from app.engines.card_generator import CardGenerator
from app.engines.rule_engine import MatchLevel, RuleResult
from app.models import DelegationOrder, MonitorEvent

from factories import make_event, make_order

# 这些路由内部会调用同步的 DeepSeek / 高德 / 子进程 / SQLAlchemy DB，若写成 async def 会阻塞整个事件循环；
# 统一写成同步 def，由 FastAPI 放进线程池执行。
REST_ROUTERS = [
    orders.router,
    cards.router,
    receipts.router,
    users.router,
    demo.router,
    flight.router,
]


def test_all_rest_routes_are_sync_functions():
    checked = 0
    for router in REST_ROUTERS:
        for route in router.routes:
            endpoint = getattr(route, "endpoint", None)
            if endpoint is None:
                continue
            checked += 1
            assert not inspect.iscoroutinefunction(endpoint), (
                f"REST 路由不应是 async def（会阻塞事件循环）: {route.path} -> {endpoint.__name__}"
            )
    assert checked >= 20  # 防止路由集合为空导致假通过


def _card_event_dict(event_id: str = "evt-test-0001") -> dict:
    return {
        "event_id": event_id,
        "source": "ticket",
        "channel": "official",
        "type": "refund",
        "payload": {
            "target": "周六·梵高光影艺术展",
            "date": "2026-12-26",
            "price": 180,
            "quantity": 2,
        },
    }


def test_window_override_is_scoped_and_thread_isolated(session_factory):
    """单次注入的确认窗口覆盖：退出 with 自动恢复，且不污染其他线程（并发注入互不影响）。"""
    gen = CardGenerator(confirm_window_minutes=15, now_fn=lambda: datetime(2027, 1, 1, 0, 0, 0))
    rule_result = RuleResult(passed=True, match_level=MatchLevel.FULL, reasons=["来源是官方渠道"])
    event_dict = _card_event_dict()

    with session_factory.begin() as session:
        order = make_order()
        event = make_event()
        session.add_all([order, event])
        session.flush()
        order_id, event_id = order.id, event.id

        default_card = gen.generate(session, order, event, event_dict, rule_result)
        assert default_card.deadline_at == datetime(2027, 1, 1, 0, 15, 0)

        with gen.window_override(0):
            short_card = gen.generate(session, order, event, event_dict, rule_result)
            assert short_card.deadline_at == datetime(2027, 1, 1, 0, 0, 0)

        restored = gen.generate(session, order, event, event_dict, rule_result)
        assert restored.deadline_at == datetime(2027, 1, 1, 0, 15, 0)

    # 主线程处于 override(0) 时，另一线程生成的卡片仍用默认 15 分钟
    started, release = threading.Event(), threading.Event()
    other: dict = {}

    def worker() -> None:
        started.set()
        release.wait(2)
        with session_factory.begin() as s2:
            o2 = s2.get(DelegationOrder, order_id)
            e2 = s2.get(MonitorEvent, event_id)
            card = gen.generate(s2, o2, e2, event_dict, rule_result)
            other["deadline_at"] = card.deadline_at

    with gen.window_override(0):
        thread = threading.Thread(target=worker)
        thread.start()
        assert started.wait(2)
        release.set()
        thread.join(3)
    assert other["deadline_at"] == datetime(2027, 1, 1, 0, 15, 0)


def test_demo_reset_waits_for_inflight_poll(runtime):
    """演示重置与真实巡检互斥：巡检进行中时 reset 会等待，避免结果写回已清空的现场。"""
    from app.api.demo import reset_demo
    from app.services.real_flight import RealFlightPoller

    class _EmptySource:
        def search_flights(self, origin, dest, date):
            return []

    runtime.real_flight_poller = RealFlightPoller(
        runtime.session_factory, runtime.bus, _EmptySource()
    )
    done = threading.Event()

    def worker() -> None:
        reset_demo(runtime)
        done.set()

    try:
        with runtime.real_flight_poller.exclusive():
            thread = threading.Thread(target=worker)
            thread.start()
            assert not done.wait(0.2)  # 巡检锁被占用：重置在等待
        assert done.wait(2)  # 释放后重置完成
        thread.join(2)
    finally:
        runtime.real_flight_poller = None
