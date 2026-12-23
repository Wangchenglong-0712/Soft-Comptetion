"""国内补通知通道（企业微信 / 钉钉 / Bark）、outbox 重试与通知通道自检 API。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import DecisionCard
from app.runtime import build_runtime
from app.services.extra_notifiers import BarkNotifier, DingTalkNotifier, WeComNotifier
from app.services.outbox import OutboxService

from factories import make_order


def _sample():
    order = make_order(user_id="u_demo")
    order.id = 3
    card = DecisionCard(
        id=7,
        order_id=3,
        event_id=1,
        title="福州-成都降价出现啦！",
        price=780,
        quantity=2,
        deadline_at=datetime(2027, 2, 14, 12, 45, 0),
        reasons=["来源是官方链接"],
    )
    return order, card


def _notifier(cls, *, status=500):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if status >= 400:
            return httpx.Response(status, text="down")
        return httpx.Response(200, json={"ok": True})

    notifier = cls(
        "https://example.invalid/push",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return notifier, captured


def test_wecom_and_dingtalk_payload_format():
    order, card = _sample()
    for cls, channel in ((WeComNotifier, "wecom"), (DingTalkNotifier, "dingtalk")):
        notifier, captured = _notifier(cls, status=200)
        assert notifier.channel == channel
        assert notifier.notify(order, card) is True
        body = json.loads(captured[-1].content.decode("utf-8"))
        assert set(body) == {"msgtype", "text"}
        assert body["msgtype"] == "text"
        assert "望航" in body["text"]["content"]
        assert "福州-成都" in body["text"]["content"]


def test_bark_payload_and_send_test():
    order, card = _sample()
    notifier, captured = _notifier(BarkNotifier, status=200)
    assert notifier.channel == "bark"
    assert notifier.notify(order, card) is True
    body = json.loads(captured[-1].content.decode("utf-8"))
    assert body["group"] == "wingwatch"
    assert "决策卡" in body["title"]
    assert "福州-成都" in body["body"] or "望航" in body["body"]
    ok, error = notifier.send_test()
    assert ok is True and error is None
    test_body = json.loads(captured[-1].content.decode("utf-8"))
    assert "测试" in test_body["title"]


def test_extra_channel_failure_enqueues_outbox_and_retries(session_factory):
    now = [datetime(2026, 12, 23, 10, 0, 0)]
    outbox = OutboxService(
        session_factory,
        now_fn=lambda: now[0],
        base_backoff_seconds=10,
        default_max_attempts=3,
    )
    requests: list[httpx.Request] = []
    fail = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500, text="boom") if fail[0] else httpx.Response(200, json={"ok": True})

    notifier = WeComNotifier(
        "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=secret",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        outbox=outbox,
        retry_base_seconds=10,
        max_attempts=3,
    )
    order, card = _sample()
    assert notifier.notify(order, card) is False
    row = outbox.list_deliveries()[0]
    assert row["channel"] == "wecom" and row["status"] == "pending"
    now[0] += timedelta(seconds=11)
    fail[0] = False
    stats = outbox.retry_due({"wecom": notifier.send_raw})
    assert stats == {"checked": 1, "sent": 1, "failed": 0, "skipped": 0}
    assert outbox.stats()["sent"] == 1
    retry_body = json.loads(requests[-1].content.decode("utf-8"))
    assert set(retry_body) == {"msgtype", "text"}


def test_runtime_wires_extra_channels_and_selfcheck_endpoint(session_factory):
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        public_data_enabled=False,
        real_flight_enabled=False,
        quiet_hours_start=None,
        quiet_hours_end=None,
        notify_wecom_webhook_url="https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=test",
        notify_dingtalk_webhook_url="https://oapi.dingtalk.com/robot/send?access_token=test",
        notify_bark_url="https://api.day.app/test-key",
    )
    runtime = build_runtime(session_factory, settings=settings)
    assert {"wecom", "dingtalk", "bark", "web_push", "ws"}.issubset(runtime.notify_channels)
    assert "wecom" in runtime.outbox_senders
    assert "dingtalk" in runtime.outbox_senders
    assert "bark" in runtime.outbox_senders

    # 用 MockTransport 替换测试通道 HTTP，验证逐通道结果与错误原因
    runtime.notify_channels["wecom"]._http = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"ok": True}))
    )
    runtime.notify_channels["dingtalk"]._http = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(500, text="nope"))
    )
    runtime.notify_channels["bark"]._http = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json={"code": 200}))
    )
    app = create_app(runtime=runtime)
    with TestClient(app) as client:
        assert client.post("/api/me/notifications/test").status_code == 401
        reg = client.post("/api/users/register").json()
        headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}

        status_resp = client.get("/api/me/notifications/status", headers=headers)
        assert status_resp.status_code == 200
        channel_names = {item["channel"] for item in status_resp.json()["channels"]}
        assert {"wecom", "dingtalk", "bark", "web_push"}.issubset(channel_names)
        assert "test-key" not in json.dumps(status_resp.json())
        assert "access_token" not in json.dumps(status_resp.json())

        test_resp = client.post("/api/me/notifications/test", headers=headers)
        assert test_resp.status_code == 200
        body = test_resp.json()
        by_channel = {item["channel"]: item for item in body["results"]}
        assert by_channel["wecom"]["ok"] is True
        assert by_channel["dingtalk"]["ok"] is False and by_channel["dingtalk"]["error"]
        assert by_channel["bark"]["ok"] is True
        assert body["any_ok"] is True
        assert body["channel_count"] == len(body["results"])
