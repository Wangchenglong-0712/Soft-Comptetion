"""AI 决策解释与校准概率测试（零网络）：本地模板 / 云端事实数字护栏 / 降级 / 权限 / 审计。"""

from __future__ import annotations

from datetime import timedelta

from app.enums import EventChannel, EventSource, EventType, OrderCategory, OrderStatus
from app.models import DecisionCard, MonitorEvent
from app.services.clock import now_utc

from factories import make_order
from test_price_forecast import _create_order, _insert_snapshots, _register


class FakeLLM:
    model = "mock-explain-llm"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def chat_json(self, system_prompt, user_prompt, **kwargs):
        self.calls += 1
        if self.error:
            raise self.error
        return self.payload


def _pending_card_for(runtime, order_id: int) -> int:
    with runtime.session_factory.begin() as session:
        event = MonitorEvent(
            event_id=f"evt-explain-card-{order_id}",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={
                "flight_no": "MF1001",
                "route": "福州-成都",
                "date": "2027-02-14",
                "price": 720,
                "seats": 5,
                "source_type": "real",
            },
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=720,
            quantity=2,
            deadline_at=now_utc() + timedelta(minutes=15),
            reasons=["低于预算 ¥800"],
        )
        session.add(card)
        session.flush()
        return card.id


def test_forecast_exposes_calibrated_probability_and_backtest_diagnostics(user_client, runtime):
    _reg, headers = _register(user_client)
    order_id, order = _create_order(user_client, headers)
    _insert_snapshots(runtime, order, [1100, 1000, 920, 860, 800, 760, 720])
    res = user_client.get(f"/api/orders/{order_id}/forecast", headers=headers)
    assert res.status_code == 200, res.text
    report = res.json()["forecast"]
    assert 0.05 <= report["probability_buy"] <= 0.95
    assert report["probability_percent"] == int(round(report["probability_buy"] * 100))
    assert report["probability_label"] in ("偏高", "中等", "偏低")
    calibration = report["calibration"]
    assert calibration["method"] == "score_sigmoid_backtest_shrink"
    assert calibration["brier_score"] is not None and calibration["brier_score"] >= 0
    assert isinstance(calibration["bins"], list)
    assert calibration["note"]
    assert report["backtest"]["brier_score"] is not None
    assert isinstance(report["backtest"]["calibration_bins"], list)
    assert report["model"] == "local-linear-calibrated-v2"


def test_decision_explain_local_template_and_audit(user_client, runtime, client):
    reg, headers = _register(user_client)
    order_id, order = _create_order(user_client, headers)
    _insert_snapshots(runtime, order, [1100, 1000, 920, 860, 800, 760, 720])
    res = user_client.get(f"/api/orders/{order_id}/explain", headers=headers)
    assert res.status_code == 200, res.text
    exp = res.json()["explain"]
    assert exp["order_id"] == order_id
    assert exp["source"] == "local_model"
    assert exp["mode"] == "local"
    assert exp["stance"] in ("buy_now", "watch", "wait", "insufficient_data")
    assert exp["headline"]
    assert exp["reasons"] and exp["risks"]
    assert exp["forecast"]["probability_percent"] is not None
    assert exp["disclaimer"]
    assert exp["invocation_id"] is not None
    assert exp["card"] is None
    invocations = client.get("/api/ai/invocations", params={"user_id": reg["user_id"]}).json()["invocations"]
    row = next(i for i in invocations if i["purpose"] == "decision_explain")
    assert row["order_id"] == order_id
    assert row["mode"] == "local"
    # 其他用户不可见；管理员可访问；非机票 409；不存在 404
    _, other_headers = _register(user_client)
    assert user_client.get(f"/api/orders/{order_id}/explain", headers=other_headers).status_code == 404
    assert client.get(f"/api/orders/{order_id}/explain").status_code == 200
    assert user_client.get("/api/orders/99999/explain", headers=headers).status_code == 404
    with runtime.session_factory.begin() as session:
        ticket = make_order(
            user_id=reg["user_id"],
            category=OrderCategory.TICKET,
            status=OrderStatus.WATCHING,
            conditions={"date": "2027-02-14"},
            target="展览退票",
        )
        session.add(ticket)
        session.flush()
        ticket_id = ticket.id
    assert user_client.get(f"/api/orders/{ticket_id}/explain", headers=headers).status_code == 409


def test_decision_explain_includes_pending_card_context(user_client, runtime):
    _reg, headers = _register(user_client)
    order_id, order = _create_order(user_client, headers)
    _insert_snapshots(runtime, order, [1100, 1000, 920, 860, 800, 760, 720])
    card_id = _pending_card_for(runtime, order_id)
    res = user_client.get(
        f"/api/orders/{order_id}/explain", params={"card_id": card_id}, headers=headers
    )
    assert res.status_code == 200, res.text
    exp = res.json()["explain"]
    assert exp["card"]["id"] == card_id
    assert any("命中" in reason or "决策卡" in reason for reason in exp["reasons"])
    assert exp["headline"].startswith("已命中预算")


def test_decision_explain_cloud_grounding_and_fallback(user_client, runtime):
    reg, headers = _register(user_client)
    order_id, order = _create_order(user_client, headers)
    _insert_snapshots(runtime, order, [1100, 1000, 920, 860, 800, 760, 720])
    runtime.explain._llm = FakeLLM(
        {
            "stance": "buy_now",
            "headline": "当前更偏向可考虑锁定",
            "reasons": ["当前估算价 ¥720，接近历史低位 ¥720"],
            "risks": ["价格预测基于历史报价统计，不构成价格保证"],
            "preference_notes": [],
        }
    )
    ok = user_client.get(f"/api/orders/{order_id}/explain", headers=headers)
    assert ok.status_code == 200, ok.text
    exp = ok.json()["explain"]
    assert exp["source"] == "cloud_llm"
    assert exp["provider"] == "deepseek"
    assert exp["stance"] == "buy_now"
    assert "720" in exp["reasons"][0]
    invocations = runtime.ai_audit.list_invocations(user_id=reg["user_id"])["invocations"]
    assert any(i["purpose"] == "decision_explain" and i["mode"] == "cloud" for i in invocations)

    runtime.explain._llm = FakeLLM(
        {
            "stance": "buy_now",
            "headline": "已经帮你以 ¥9999 锁定",
            "reasons": ["只需 ¥9999"],
            "risks": [],
            "preference_notes": [],
        }
    )
    bad = user_client.get(f"/api/orders/{order_id}/explain", headers=headers)
    assert bad.status_code == 200, bad.text
    exp_bad = bad.json()["explain"]
    assert exp_bad["source"] == "local_model"
    assert exp_bad["mode"] == "fallback"
    assert "事实之外的数字" in exp_bad["fallback_reason"]
    assert "9999" not in exp_bad["headline"]

    runtime.ai_policy.set(reg["user_id"], cloud_ai_enabled=False)
    fake = FakeLLM({"stance": "buy_now", "headline": "x", "reasons": [], "risks": []})
    runtime.explain._llm = fake
    local_only = user_client.get(f"/api/orders/{order_id}/explain", headers=headers).json()["explain"]
    assert fake.calls == 0
    assert local_only["mode"] == "local"
    assert "仅本地 AI" in local_only["fallback_reason"]


def test_decision_explain_status_feature(user_client):
    status = user_client.get("/api/ai/status").json()
    assert "decision_explain" in status["features"]
    assert status["explain"]["enabled"] is True
