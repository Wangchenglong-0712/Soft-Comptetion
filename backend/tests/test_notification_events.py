"""通知通道最近投递结果、失败回退判断、事件清理与数据主权测试。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import NotificationChannelEvent
from app.services.notifier import MultiNotifier
from app.services.retention import prune_old_data

from factories import make_order


class _Channel:
    def __init__(self, channel, *, is_in_app=False, outcome=None, error=None):
        self.channel = channel
        self.is_in_app = is_in_app
        self._outcome = outcome
        self._error = error
        self.calls = 0
        self.seen_args = []

    def notify(self, order, card):
        self.calls += 1
        self.seen_args.append((order, card))
        if self._error:
            raise RuntimeError(self._error)
        return self._outcome

    def notify_daily_brief(self, user_id, brief):
        self.calls += 1
        self.seen_args.append((user_id, brief))
        return self._outcome


def test_multi_notifier_records_each_channel_and_falls_back_to_other_channels():
    order = make_order(user_id="u_evt")
    recorded = []
    failing_primary = _Channel("wecom", outcome=False)
    broken = _Channel("bark", error="network down")
    working_fallback = _Channel("dingtalk", outcome=True)
    in_app = _Channel("ws", is_in_app=True, outcome=None)
    multi = MultiNotifier(
        [in_app, failing_primary, broken, working_fallback],
        recorder=lambda **kwargs: recorded.append(kwargs),
    )
    results = multi.notify(order, object())
    by_channel = {item["channel"]: item for item in results}
    assert by_channel["wecom"]["ok"] is False
    assert by_channel["bark"]["ok"] is False and by_channel["bark"]["error"] == "network down"
    assert by_channel["dingtalk"]["ok"] is True
    assert by_channel["ws"]["ok"] is True
    assert working_fallback.calls == 1 and in_app.calls == 1
    assert [item["channel"] for item in recorded] == ["ws", "wecom", "bark", "dingtalk"]
    assert all(item["user_id"] == "u_evt" for item in recorded)
    assert multi.last_results == results


def test_multi_notifier_respects_external_opt_out_and_records_daily_brief():
    order = make_order(user_id="u_quiet", conditions={"notify_external": "false"})
    external = _Channel("wecom", outcome=True)
    in_app = _Channel("ws", is_in_app=True)
    recorded = []
    multi = MultiNotifier(
        [in_app, external], recorder=lambda **kwargs: recorded.append(kwargs)
    )
    multi.notify(order, object())
    assert external.calls == 0 and in_app.calls == 1
    brief_recorded = []
    multi._recorder = lambda **kwargs: brief_recorded.append(kwargs)
    results = multi.notify_daily_brief("u_daily", {"headline": "今日简报"})
    assert {item["channel"] for item in results} == {"ws", "wecom"}
    assert all(item["user_id"] == "u_daily" for item in brief_recorded)


def test_notification_api_records_test_results_status_and_degraded_fallback(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}

    status_before = user_client.get("/api/me/notifications/status", headers=headers).json()
    web_push = next(
        item for item in status_before["channels"] if item["channel"] == "web_push"
    )
    assert web_push["last_event"] is None
    # 只有 Web Push 已配置但没有订阅：尚未验证 -> 测试后记录失败并判定降级
    tested = user_client.post("/api/me/notifications/test", headers=headers).json()
    assert tested["channel_count"] >= 1
    assert tested["fallback"]["state"] == "all_failed"
    assert tested["fallback"]["degraded"] is True
    status_after = user_client.get("/api/me/notifications/status", headers=headers).json()
    web_push_after = next(
        item for item in status_after["channels"] if item["channel"] == "web_push"
    )
    assert web_push_after["last_event"]["ok"] is False
    assert "未订阅" in web_push_after["last_event"]["error"]

    # 加入一个可用补通道后，再测一次 -> 部分失败但由其他通道接管（fallback_used）
    class WorkingChannel:
        def send_test(self):
            return True, None

    runtime.notify_channels["wecom"] = WorkingChannel()
    tested_partial = user_client.post("/api/me/notifications/test", headers=headers).json()
    assert tested_partial["any_ok"] is True
    assert tested_partial["fallback"]["state"] == "partial_fallback"
    assert tested_partial["fallback"]["fallback_used"] is True
    assert tested_partial["fallback"]["degraded"] is False
    assert "wecom" in tested_partial["fallback"]["ok_channels"]
    assert "web_push" in tested_partial["fallback"]["failed_channels"]

    history = runtime.notification_events.recent_for_user(reg["user_id"])
    assert any(item["channel"] == "wecom" and item["kind"] == "channel_test" for item in history)


def test_notification_events_pruned_and_deleted_with_user(runtime):
    uid, _ = runtime.user_service.register()
    old = datetime.utcnow() - timedelta(days=120)
    with runtime.session_factory.begin() as session:
        session.add(
            NotificationChannelEvent(
                user_id=uid,
                channel="web_push",
                kind="decision_card",
                ok=False,
                error="old failure",
                created_at=old,
            )
        )
        session.add(
            NotificationChannelEvent(
                user_id=uid,
                channel="wecom",
                kind="channel_test",
                ok=True,
                created_at=datetime.utcnow(),
            )
        )
    pruned = prune_old_data(runtime.session_factory, days=90)
    assert pruned["deleted"]["notification_channel_events"] == 1
    with runtime.session_factory() as session:
        left = list(session.scalars(select(NotificationChannelEvent)).all())
        assert len(left) == 1 and left[0].channel == "wecom"

    exported = runtime.audit_chain.export_user(uid)
    assert len(exported["data"]["notification_channel_events"]) == 1
    deleted = runtime.audit_chain.delete_user_data(uid)
    assert deleted["deleted"]["notification_channel_events"] == 1
    with runtime.session_factory() as session:
        assert session.scalars(select(NotificationChannelEvent)).all() == []
