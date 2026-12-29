"""AI 主理闭环测试：分级授权可逆小代办 / 每日值守站会 / 每周复盘 / 偏好观察（零网络）。"""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import select

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.models import (
    AIAutoAction,
    DailyBrief,
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    FlightReminder,
    MonitorEvent,
    OrderPollDiagnostic,
    OrderShare,
    Receipt,
)
from app.services.clock import now_utc


def _register(client) -> tuple[str, dict]:
    reg = client.post("/api/users/register").json()
    return reg["user_id"], {
        "X-User-Id": reg["user_id"],
        "X-User-Secret": reg["user_secret"],
    }


def _create_order(client, headers, *, autonomy="assist", budget=800, route="福州-成都", date="2027-02-14", activate=True):
    payload = {
        "user_id": headers["X-User-Id"],
        "target": route,
        "category": "flight",
        "conditions": {"route": route, "date": date},
        "quantity": 1,
        "budget_max": budget,
        "ai_autonomy": autonomy,
    }
    resp = client.post("/api/orders", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["ai_autonomy"] == autonomy
    if activate:
        resp2 = client.post(f"/api/orders/{order['id']}/activate", headers=headers)
        assert resp2.status_code == 200, resp2.text
        order = resp2.json()["order"]
    return order


def _seed_card(runtime, order_id, *, price=780, status=CardStatus.PENDING, weather=None):
    with runtime.session_factory.begin() as session:
        event = MonitorEvent(
            event_id=f"evt-flow-{order_id}-{price}-{status.value}",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"route": "福州-成都", "date": "2027-02-14", "price": price, "flight_no": "CA1001"},
            occurred_at=now_utc(),
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=price,
            quantity=1,
            deadline_at=now_utc() + timedelta(minutes=15) if status is CardStatus.PENDING else now_utc(),
            status=status,
            weather=weather,
            comparisons=[
                {"flight_no": "MF2001", "price": price + 80, "depart_time": "08:00"}
            ],
            reasons=["低于预算"],
        )
        session.add(card)
        session.flush()
        return card.id


# ---------- 分级授权 + AI 可逆小代办 ----------


def test_autonomy_patch_and_card_hit_auto_actions_undo(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, autonomy="assist")
    order_id = order["id"]
    # 授权档位可调整：assist -> advise -> assist
    patched = user_client.patch(
        f"/api/orders/{order_id}/autonomy", json={"ai_autonomy": "advise"}, headers=headers
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["order"]["ai_autonomy"] == "advise"
    patched = user_client.patch(
        f"/api/orders/{order_id}/autonomy", json={"ai_autonomy": "assist"}, headers=headers
    )
    assert patched.json()["order"]["ai_autonomy"] == "assist"
    assert (
        user_client.patch(
            f"/api/orders/{order_id}/autonomy", json={"ai_autonomy": "auto_buy"}, headers=headers
        ).status_code
        == 422
    )
    # 开启搭子共享，触发消息草稿
    with runtime.session_factory.begin() as session:
        session.add(
            OrderShare(order_id=order_id, code="SHARE888", created_by=user_id, active=True)
        )
    card_id = _seed_card(runtime, order_id, price=780, weather="明天有阵雨")
    log = runtime.ai_watch.on_card_hit(order_id, card_id)
    assert log is not None and log["action"] == "card_advice"

    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    types = {item["action_type"] for item in actions}
    assert {"alternatives_digest", "share_message_draft"} <= types
    for item in actions:
        assert item["status"] == "done"
    draft = next(item for item in actions if item["action_type"] == "share_message_draft")
    assert "飞猪官方页面" in draft["payload"]["text"]
    digest = next(item for item in actions if item["action_type"] == "alternatives_digest")
    assert "MF2001" in digest["summary"] or "780" in digest["summary"]
    assert digest["payload"]["advice"]["recommendation"] in (
        "buy_now",
        "compare",
        "wait",
        "watch",
        "insufficient",
    )
    # 每条动作都写回执（审计链）与 AI 审计
    with runtime.session_factory() as session:
        receipts = session.scalars(
            select(Receipt).where(
                Receipt.order_id == order_id, Receipt.action == ReceiptAction.AI_ACTION
            )
        ).all()
        assert len(receipts) == 2
    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    assert sum(1 for i in invocations if i["purpose"] == "ai_auto_action") == 2

    # 另一用户不能撤销
    _other, other_headers = _register(user_client)
    assert (
        user_client.post(f"/api/ai/actions/{draft['id']}/undo", headers=other_headers).status_code
        == 403
    )
    undone = user_client.post(f"/api/ai/actions/{draft['id']}/undo", headers=headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()["action"]["status"] == "undone"
    # 重复撤销 409
    assert (
        user_client.post(f"/api/ai/actions/{draft['id']}/undo", headers=headers).status_code
        == 409
    )


def test_advise_autonomy_does_not_auto_act(user_client, runtime):
    _user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, autonomy="advise")
    card_id = _seed_card(runtime, order["id"], price=760)
    runtime.ai_watch.on_card_hit(order["id"], card_id)
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    assert actions == []
    with runtime.session_factory() as session:
        assert (
            session.scalars(
                select(AIAutoAction).where(AIAutoAction.order_id == order["id"])
            ).first()
            is None
        )


def test_payment_confirmed_auto_checklist_and_undo(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, autonomy="assist")
    order_id = order["id"]
    _seed_card(runtime, order_id, price=780, status=CardStatus.CONFIRMED, weather="明天有阵雨")
    # 直接把订单置于待付款状态（真实链接单确认后/截图回填后的状态）
    with runtime.session_factory.begin() as session:
        row = session.get(DelegationOrder, order_id)
        row.status = OrderStatus.AWAITING_PAYMENT
        row.payment_url = "https://flight.alitrip.com/booking/demo"
        row.payment_total = 780
        row.payment_quantity = 1
        row.payment_deadline_at = now_utc() + timedelta(minutes=30)
    confirm = user_client.post(
        f"/api/orders/{order_id}/payment/confirm",
        json={"order_no": "FLIGGY123456", "paid_amount": 780},
        headers=headers,
    )
    assert confirm.status_code == 200, confirm.text
    assert confirm.json()["order"]["status"] == "executed"
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    checklist = next(item for item in actions if item["action_type"] == "checklist_add")
    item_ids = checklist["payload"]["reminder_item_ids"]
    assert len(item_ids) >= 1
    assert any("防雨" in title or "伞" in title for title in checklist["payload"]["titles"])
    reminders = user_client.get(f"/api/orders/{order_id}/reminders", headers=headers).json()["reminder"]
    titles = [item["title"] for item in reminders["items"]]
    assert any("防雨" in title or "伞" in title for title in titles)

    undone = user_client.post(f"/api/ai/actions/{checklist['id']}/undo", headers=headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()["removed_items"] >= 1
    with runtime.session_factory() as session:
        for item_id in item_ids:
            assert session.get(FlightReminder, item_id) is None
        undone_receipts = session.scalars(
            select(Receipt).where(
                Receipt.order_id == order_id,
                Receipt.action == ReceiptAction.AI_ACTION_UNDONE,
            )
        ).all()
        assert len(undone_receipts) == 1


# ---------- 每日 AI 值守站会 ----------


def test_standup_view_and_reply_creates_pending_proposal_confirm(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, budget=800)
    order_id = order["id"]
    standup = user_client.get("/api/ai/standup?generate=true", headers=headers)
    assert standup.status_code == 200, standup.text
    body = standup.json()
    assert body["session_id"].startswith("standup-")
    assert body["brief"] is not None
    assert body["brief"]["order_count"] == 1
    assert "把预算改成 900" in body["quick_prompts"]

    reply = user_client.post(
        "/api/ai/standup/reply", json={"text": "预算提到 900"}, headers=headers
    )
    assert reply.status_code == 200, reply.text
    result = reply.json()["result"]
    assert result["session_id"] == body["session_id"]
    # 修改类动作只能是待确认方案
    proposals = result["proposals"]
    assert proposals, result
    update = next(p for p in proposals if p["action"] == "update_order")
    assert update["payload"]["patch"].get("budget_max") == 900
    session_id = result["session_id"]
    proposal_id = update["proposal_id"]

    # 确认前委托未改
    current = user_client.get(f"/api/orders/{order_id}", headers=headers).json()["order"]
    assert current["budget_max"] == 800
    confirm = user_client.post(
        f"/api/agent/sessions/{session_id}/proposals/{proposal_id}/confirm",
        headers=headers,
    )
    assert confirm.status_code == 200, confirm.text
    current = user_client.get(f"/api/orders/{order_id}", headers=headers).json()["order"]
    assert current["budget_max"] == 900

    # 站会再次打开时能看到待确认/最近动态
    again = user_client.get("/api/ai/standup", headers=headers).json()
    assert again["session_id"] == session_id
    assert again["runs"]
    assert "auto_actions" in again
    assert "clarifications" in again


# ---------- 每周等待复盘 ----------


def test_weekly_review_counts_and_disclaimer(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, budget=800)
    order_id = order["id"]
    with runtime.session_factory.begin() as session:
        session.add_all(
            [
                OrderPollDiagnostic(
                    order_id=order_id,
                    route="福州-成都",
                    query_dates="2027-02-14",
                    total_quotes=3,
                    eligible=2,
                    in_budget=0,
                    outcome="over_budget",
                    rejected={},
                    created_at=now_utc() - timedelta(days=1),
                ),
                OrderPollDiagnostic(
                    order_id=order_id,
                    route="福州-成都",
                    query_dates="2027-02-14",
                    total_quotes=0,
                    eligible=0,
                    in_budget=0,
                    outcome="no_quotes",
                    rejected={},
                    created_at=now_utc() - timedelta(days=2),
                ),
            ]
        )
    card_id = _seed_card(runtime, order_id, price=780, status=CardStatus.REJECTED)
    resp = user_client.get("/api/me/wait-recap/weekly", headers=headers)
    assert resp.status_code == 200, resp.text
    review = resp.json()
    assert review["format"] == "wingwatch-weekly-review-v1"
    assert review["period"]["days"] == 7
    assert review["activity"]["polls"] == 2
    assert review["activity"]["by_outcome"]["over_budget"] == 1
    assert review["activity"]["cards"]["rejected"] >= 1
    assert review["top_blockers"][0]["outcome"] == "over_budget"
    assert "等待体检" in review["top_blockers"][0]["advice"]
    assert review["insights"]
    assert "不代付" in review["disclaimer"]
    assert "all_time" in review and "orders_total" in review["all_time"]
    assert review["activity"]["polls"] >= 2
    assert card_id is not None


# ---------- 可见偏好学习（改单行为） ----------


def test_preference_observation_from_order_edit_accept_and_dismiss(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, budget=800)
    order_id = order["id"]
    # 用户明确改单：预算 800 -> 700、时段改为晚班
    upd = user_client.post(
        f"/api/orders/{order_id}/update",
        json={"patch": {"budget_max": 700}},
        headers=headers,
    )
    assert upd.status_code == 200, upd.text
    prefs = user_client.get("/api/me/preferences", headers=headers).json()["preferences"]
    obs = prefs["observations"]
    pending = [item for item in obs if item["status"] == "pending"]
    budget_obs = next(item for item in pending if item["key"] == "budget_max")
    assert budget_obs["proposed_value"] == 700
    assert budget_obs["evidence_count"] >= 1
    assert budget_obs["evidence_refs"]

    accepted = user_client.post(
        f"/api/me/preferences/observations/{budget_obs['id']}/accept", headers=headers
    )
    assert accepted.status_code == 200, accepted.text
    profile = accepted.json()["preferences"]
    assert profile["entries"]["budget_max"]["value"] == 700
    assert profile["entries"]["budget_max"]["source"] == "manual"
    assert any(
        o["id"] == budget_obs["id"] and o["status"] == "accepted"
        for o in profile["observations"]
    )

    # 第二次改单产生新观察 -> 忽略
    upd2 = user_client.post(
        f"/api/orders/{order_id}/update",
        json={"patch": {"budget_max": 750}},
        headers=headers,
    )
    assert upd2.status_code == 200, upd2.text
    prefs2 = user_client.get("/api/me/preferences", headers=headers).json()["preferences"]
    obs2 = next(
        item
        for item in prefs2["observations"]
        if item["status"] == "pending" and item["proposed_value"] == 750
    )
    dismissed = user_client.post(
        f"/api/me/preferences/observations/{obs2['id']}/dismiss", headers=headers
    )
    assert dismissed.status_code == 200, dismissed.text
    profile2 = dismissed.json()["preferences"]
    assert profile2["entries"]["budget_max"]["value"] == 700  # 忽略不修改偏好
    assert any(
        o["id"] == obs2["id"] and o["status"] == "dismissed"
        for o in profile2["observations"]
    )

    # 每周复盘也带出偏好观察
    weekly = user_client.get("/api/me/wait-recap/weekly", headers=headers).json()
    assert "preference_observations" in weekly


# ---------- 默认 AI 主导 / 激活即接管 / 主动提醒与策略草稿 / 站会自动刷新 ----------


def test_default_assist_and_proactive_artifacts_with_undo(user_client, runtime):
    user_id, headers = _register(user_client)
    # 不显式传 ai_autonomy：服务端默认 assist（AI 主导，可撤销）
    payload = {
        "user_id": headers["X-User-Id"],
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
    }
    resp = user_client.post("/api/orders", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    assert order["ai_autonomy"] == "assist"
    order_id = order["id"]
    act = user_client.post(f"/api/orders/{order_id}/activate", headers=headers)
    assert act.status_code == 200, act.text
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    assert actions == []

    # 价格下降触发 AI 主动提醒（本地兜底路径）→ 首次值守生成值守计划 + 价格洞察备忘
    with runtime.session_factory.begin() as session:
        for idx, price in enumerate((1000, 900)):
            session.add(
                FlightPriceSnapshot(
                    route="福州-成都",
                    date="2027-02-14",
                    min_price=price,
                    flight_no=f"CZ{idx}",
                    price_basis="final",
                    checked_at=now_utc() - timedelta(hours=2 - idx),
                )
            )
    log_notify = runtime.ai_watch.evaluate_order(order_id, trigger="poll", allow_cloud=False)
    assert log_notify["action"] == "notify"
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    plan = next(a for a in actions if a["action_type"] == "watch_plan_digest")
    assert "AI" in plan["title"]
    assert plan["payload"]["route"] == "福州-成都"
    # 撤销值守计划摘要（仅标记撤销，不改委托）
    undone = user_client.post(f"/api/ai/actions/{plan['id']}/undo", headers=headers)
    assert undone.status_code == 200, undone.text
    assert undone.json()["action"]["status"] == "undone"
    note = next(a for a in actions if a["action_type"] == "price_insight_note")
    assert note["payload"]["signal"] in (None, "price_drop")
    assert "900" in note["summary"] and "800" in note["summary"]
    note_undo = user_client.post(f"/api/ai/actions/{note['id']}/undo", headers=headers)
    assert note_undo.status_code == 200, note_undo.text

    # 历史候选 + 未命中诊断 → AI 值守生成策略建议 → 助手代办生成策略草稿（去重）
    with runtime.session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route="福州-成都",
                date="2027-02-14",
                flight_no="CA1001",
                airline="国航",
                journey_type="直达",
                depart_time="20:00",
                cabin_class="经济舱",
                seats=9,
                price=850,
                price_basis="final",
                source="test",
                observed_at=now_utc() - timedelta(days=1),
            )
        )
        session.add(
            OrderPollDiagnostic(
                order_id=order_id,
                route="福州-成都",
                query_dates="2027-02-14",
                total_quotes=3,
                eligible=2,
                in_budget=0,
                outcome="over_budget",
                rejected={},
                created_at=now_utc(),
            )
        )
    log_strategy = runtime.ai_watch.evaluate_order(
        order_id, trigger="manual", allow_cloud=False
    )
    assert log_strategy["action"] == "strategy_proposal"
    assert log_strategy["strategy_proposal"]["id"]
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    brief = next(a for a in actions if a["action_type"] == "strategy_brief")
    assert brief["payload"]["proposal_id"] == log_strategy["strategy_proposal"]["id"]
    # 同一策略建议不会重复生成草稿
    runtime.auto_actions.on_strategy_proposal(order_id, log_strategy["strategy_proposal"])
    actions2 = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    assert sum(1 for a in actions2 if a["action_type"] == "strategy_brief") == 1
    brief_undo = user_client.post(f"/api/ai/actions/{brief['id']}/undo", headers=headers)
    assert brief_undo.status_code == 200, brief_undo.text

    # advise 档位不触发任何自主动作（激活也不生成值守计划）
    _other, other_headers = _register(user_client)
    advised = _create_order(
        user_client, other_headers, autonomy="advise", route="上海-北京", date="2027-03-01"
    )
    advised_actions = user_client.get(
        f"/api/ai/actions?order_id={advised['id']}", headers=other_headers
    ).json()["actions"]
    assert advised_actions == []


def test_standup_auto_generates_today_brief_when_stale(user_client, runtime):
    user_id, headers = _register(user_client)
    order = _create_order(user_client, headers, budget=800)
    with runtime.session_factory.begin() as session:
        session.add(
            DailyBrief(
                user_id=user_id,
                brief_date="2000-01-01",
                source="local_model",
                payload={
                    "brief_date": "2000-01-01",
                    "headline": "旧简报",
                    "summary": "旧简报",
                    "order_count": 1,
                },
                created_at=now_utc() - timedelta(days=30),
            )
        )
    # 首次值守回合（本地静默）→ 默认助手代办生成可撤销的值守计划摘要
    order_id = order["id"]
    assert (
        user_client.post(
            "/api/ai/watch/run", json={"order_id": order_id}, headers=headers
        ).status_code
        == 200
    )
    res = user_client.get("/api/ai/standup?generate=true", headers=headers)
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["brief"] is not None
    assert body["brief"]["brief_date"] != "2000-01-01"
    assert body["brief_is_today"] is True
    # 默认助手代办：首次值守生成的值守计划已进入站会「AI 已代办」
    assert any(a["action_type"] == "watch_plan_digest" for a in body["auto_actions"])
    assert body["clarifications"] == []
