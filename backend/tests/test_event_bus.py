"""事件总线测试：投递、退订、异常隔离、订阅时机。"""

from app.services.event_bus import EventBus


def test_publish_reaches_subscriber():
    bus = EventBus()
    received: list[dict] = []
    bus.subscribe(received.append)

    event = {"event_id": "evt-1", "type": "refund"}
    assert bus.publish(event) == 1
    assert received == [event]


def test_multiple_handlers_all_called():
    bus = EventBus()
    first: list[dict] = []
    second: list[dict] = []
    bus.subscribe(first.append)
    bus.subscribe(second.append)

    event = {"event_id": "evt-2"}
    assert bus.publish(event) == 2
    assert first == [event]
    assert second == [event]


def test_unsubscribe_is_idempotent():
    bus = EventBus()
    received: list[dict] = []
    unsubscribe = bus.subscribe(received.append)

    unsubscribe()
    unsubscribe()  # 二次退订不抛错

    assert bus.publish({"event_id": "evt-3"}) == 0
    assert received == []


def test_handler_exception_is_isolated():
    """一个 handler 崩溃，其他订阅者照常收到事件。"""
    bus = EventBus()
    healthy: list[dict] = []

    def boom(_: dict) -> None:
        raise RuntimeError("handler crashed")

    bus.subscribe(boom)
    bus.subscribe(healthy.append)

    event = {"event_id": "evt-4"}
    assert bus.publish(event) == 1  # 成功处理的 handler 数
    assert healthy == [event]


def test_subscribe_during_publish_takes_effect_next_event():
    """发布过程中新增的订阅从下一个事件开始生效。"""
    bus = EventBus()
    trail: list[str] = []

    def late_joiner(_: dict) -> None:
        trail.append("late")
        bus.subscribe(lambda event: trail.append("new-subscriber"))

    bus.subscribe(late_joiner)
    bus.publish({"event_id": "evt-5"})
    assert trail == ["late"]

    bus.publish({"event_id": "evt-6"})
    assert trail == ["late", "late", "new-subscriber"]


def test_clear_removes_all_subscriptions():
    bus = EventBus()
    received: list[dict] = []
    bus.subscribe(received.append)
    bus.clear()
    assert bus.publish({}) == 0
    assert received == []
