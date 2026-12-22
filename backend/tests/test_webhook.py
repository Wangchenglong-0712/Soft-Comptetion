"""可选 Webhook 推送通道与多通道扇出测试（全部 MockTransport，零网络）。"""

import json
from datetime import datetime

import httpx

from app.config import Settings
from app.models import DecisionCard
from app.runtime import build_runtime
from app.services.notifier import MultiNotifier
from app.services.webhook import WebhookNotifier, is_feishu_webhook

from factories import make_order


def _sample():
    order = make_order(user_id="u_demo")
    order.id = 3
    card = DecisionCard(
        id=7,
        order_id=3,
        event_id=1,
        title="福州-成都：降价出现！",
        price=780,
        quantity=2,
        deadline_at=datetime(2027, 2, 14, 12, 45, 0),  # UTC → 本地 20:45
        reasons=["来源是官方渠道", "¥780，比你的预算 ¥800 还低 ¥20"],
    )
    return order, card


def test_webhook_posts_robot_friendly_text_payload():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"errcode": 0})

    http = httpx.Client(transport=httpx.MockTransport(handler))
    notifier = WebhookNotifier("https://hook.example/send?key=abc", http=http)
    order, card = _sample()

    assert notifier.notify(order, card) is True
    assert len(captured) == 1
    request = captured[0]
    assert str(request.url) == "https://hook.example/send?key=abc"
    body = json.loads(request.content.decode("utf-8"))
    assert body["msgtype"] == "text"
    content = body["text"]["content"]
    assert "【望航】蹲到了：福州-成都：降价出现！" in content
    assert "¥780 × 2 张，共 ¥1560" in content
    assert "20:45" in content and "不确认不会下单" in content
    assert "来源是官方渠道" in content
    assert body["wingwatch"] == {
        "event": "decision_card",
        "order_id": 3,
        "card_id": 7,
        "user_id": "u_demo",
        "title": "福州-成都：降价出现！",
        "price": 780,
        "quantity": 2,
        "deadline_local": "20:45",
    }


def test_webhook_failure_is_swallowed():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="boom")

    http = httpx.Client(transport=httpx.MockTransport(handler))
    notifier = WebhookNotifier("https://hook.example/send", http=http)
    order, card = _sample()
    assert notifier.notify(order, card) is False  # 不抛异常

    def broken(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("network down", request=request)

    notifier2 = WebhookNotifier(
        "https://hook.example/send", http=httpx.Client(transport=httpx.MockTransport(broken))
    )
    assert notifier2.notify(order, card) is False


def test_webhook_posts_trip_reminder_text():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"errcode": 0})

    notifier = WebhookNotifier(
        "https://hook.example/send?key=abc",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    order, _ = _sample()

    ok = notifier.notify_reminder(
        order,
        {
            "stage": "eve",
            "trip_date": "2027-02-14",
            "title": "明天出发 · 2月14日",
            "body": "明天 2月14日 出发，出发前检查：身份证、充电宝。记得带伞。",
            "total": 12,
            "done": 3,
        },
    )
    assert ok is True
    body = json.loads(captured[0].content.decode("utf-8"))
    assert body["msgtype"] == "text"
    content = body["text"]["content"]
    assert content.startswith("【望航 · 提醒助手】明天出发 · 2月14日")
    assert "记得带伞" in content
    assert body["wingwatch"] == {
        "event": "trip_reminder",
        "order_id": 3,
        "user_id": "u_demo",
        "stage": "eve",
        "trip_date": "2027-02-14",
        "title": "明天出发 · 2月14日",
        "total": 12,
        "done": 3,
    }


def test_multi_notifier_fans_out_reminders_with_isolation():
    class SimpleRecorder:
        def __init__(self, fail: bool = False) -> None:
            self.fail = fail
            self.got: list[dict] = []

        def notify(self, order, card) -> None:
            pass

        def notify_blocked(self, order, event, violations) -> None:
            pass

        def notify_reminder(self, order, reminder) -> None:
            if self.fail:
                raise RuntimeError("channel down")
            self.got.append(reminder)

    class NoReminderChannel:
        def notify(self, order, card) -> None:
            pass

        def notify_blocked(self, order, event, violations) -> None:
            pass

    order, _ = _sample()
    ok_before, bad, no_method, ok_after = (
        SimpleRecorder(),
        SimpleRecorder(fail=True),
        NoReminderChannel(),
        SimpleRecorder(),
    )
    multi = MultiNotifier([ok_before, bad, no_method, ok_after])
    reminder = {"stage": "day", "title": "今天出发", "body": "带好身份证"}
    multi.notify_reminder(order, reminder)
    assert ok_before.got == [reminder] and ok_after.got == [reminder]


def test_is_feishu_webhook_detection():
    assert is_feishu_webhook("https://open.feishu.cn/open-apis/bot/v2/hook/abc-123")
    assert is_feishu_webhook("https://open.larksuite.com/open-apis/bot/v2/hook/abc-123")
    assert not is_feishu_webhook("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x")
    assert not is_feishu_webhook("https://oapi.dingtalk.com/robot/send?access_token=x")
    assert not is_feishu_webhook("https://example.com/hook")
    assert not is_feishu_webhook("")


def test_feishu_webhook_uses_feishu_text_schema_for_card_and_reminder():
    """飞书群机器人地址：决策卡与出行提醒都转换为飞书 msg_type/content.text 格式。"""
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(200, json={"code": 0, "msg": "success"})

    notifier = WebhookNotifier(
        "https://open.feishu.cn/open-apis/bot/v2/hook/abc-123",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    order, card = _sample()

    assert notifier.notify(order, card) is True
    assert notifier.notify_reminder(
        order,
        {
            "stage": "day",
            "trip_date": "2027-02-14",
            "title": "今天出发 · 2月14日",
            "body": "今天出发！记得带身份证，充电宝随身不托运。",
            "total": 12,
            "done": 2,
        },
    ) is True

    assert len(captured) == 2
    card_body = json.loads(captured[0].content.decode("utf-8"))
    assert set(card_body) == {"msg_type", "content"}
    assert card_body["msg_type"] == "text"
    assert "【望航】蹲到了：福州-成都：降价出现！" in card_body["content"]["text"]
    assert "¥780 × 2 张，共 ¥1560" in card_body["content"]["text"]

    reminder_body = json.loads(captured[1].content.decode("utf-8"))
    assert set(reminder_body) == {"msg_type", "content"}
    assert reminder_body["msg_type"] == "text"
    assert reminder_body["content"]["text"].startswith("【望航 · 提醒助手】今天出发 · 2月14日")
    assert "充电宝随身不托运" in reminder_body["content"]["text"]


def test_webhook_does_not_emit_blocked_audit():
    called: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        called.append(request)
        return httpx.Response(200)

    notifier = WebhookNotifier(
        "https://hook.example/send", http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    order, _ = _sample()
    notifier.notify_blocked(order, {"payload": {"price": 280}}, ["来源渠道不允许"])
    assert called == []


class _Recorder:
    def __init__(self, fail: bool = False) -> None:
        self.fail = fail
        self.cards: list[int] = []
        self.blocked: list[list[str]] = []

    def notify(self, order, card) -> None:
        if self.fail:
            raise RuntimeError("channel down")
        self.cards.append(card.id)

    def notify_blocked(self, order, event, violations) -> None:
        if self.fail:
            raise RuntimeError("channel down")
        self.blocked.append(list(violations))


def test_multi_notifier_isolates_failing_channel():
    order, card = _sample()
    ok_before, bad, ok_after = _Recorder(), _Recorder(fail=True), _Recorder()
    multi = MultiNotifier([ok_before, bad, ok_after])

    multi.notify(order, card)
    multi.notify_blocked(order, {"payload": {}}, ["超预算"])

    assert ok_before.cards == [7] and ok_after.cards == [7]
    assert ok_before.blocked == [["超预算"]] and ok_after.blocked == [["超预算"]]


def test_runtime_wires_webhook_only_when_configured(session_factory):
    plain = build_runtime(
        session_factory,
        settings=Settings(
            database_url="sqlite://", notify_webhook_url=None, web_push_enabled=False
        ),
    )
    assert not isinstance(plain.notifier, MultiNotifier)
    assert plain.monitor_engine._notifier is plain.notifier

    hooked = build_runtime(
        session_factory,
        settings=Settings(database_url="sqlite://", notify_webhook_url="https://hook.example/x"),
    )
    assert isinstance(hooked.notifier, MultiNotifier)
    assert hooked.monitor_engine._notifier is hooked.notifier
    # Web Push 默认启用时也作为一个独立外部通道接入 MultiNotifier
    pushed = build_runtime(
        session_factory, settings=Settings(database_url="sqlite://", web_push_enabled=True)
    )
    assert isinstance(pushed.notifier, MultiNotifier)
