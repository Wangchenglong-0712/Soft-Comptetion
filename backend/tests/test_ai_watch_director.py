"""AI 主理值守测试：策略师/购买顾问/值守回合/云端护栏与 API（零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
)
from app.models import (
    AIInvocation,
    AIStrategyProposal,
    AIWatchLog,
    DecisionCard,
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    MonitorEvent,
    OrderPollDiagnostic,
)
from app.services.ai_watch import AIWatchService
from app.services.clock import now_utc
from app.services.llm_client import LLMError

from factories import make_order


class FakeLLM:
    model = "mock-watch-llm"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0
        self.last_user_prompt = ""

    def chat_json(self, system_prompt, user_prompt, **kwargs):
        self.calls += 1
        self.last_user_prompt = user_prompt
        if self.error:
            raise self.error
        return self.payload


def _register_headers(client) -> tuple[str, dict]:
    reg = client.post("/api/users/register").json()
    return reg["user_id"], {
        "X-User-Id": reg["user_id"],
        "X-User-Secret": reg["user_secret"],
    }


def _create_flight_order(
    client,
    headers,
    *,
    route="福州-成都",
    date="2027-02-14",
    budget=800,
    target=None,
    activate=True,
) -> dict:
    payload = {
        "user_id": headers["X-User-Id"],
        "target": target or route,
        "category": "flight",
        "conditions": {"route": route, "date": date},
        "quantity": 1,
        "budget_max": budget,
    }
    resp = client.post("/api/orders", json=payload, headers=headers)
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    if activate:
        act = client.post(f"/api/orders/{order['id']}/activate", headers=headers)
        assert act.status_code == 200, act.text
        order = act.json()["order"]
    return order


def _seed_offer(
    runtime,
    *,
    route="福州-成都",
    date="2027-02-14",
    flight_no="CA1001",
    price=850,
    days_ago=1,
    depart="20:00",
    journey="直达",
    airline="国航",
):
    with runtime.session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route=route,
                date=date,
                flight_no=flight_no,
                airline=airline,
                journey_type=journey,
                depart_time=depart,
                cabin_class="经济舱",
                seats=9,
                price=price,
                price_basis="final",
                source="test",
                observed_at=now_utc() - timedelta(days=days_ago),
            )
        )


def _seed_diagnostic(runtime, order_id: int, outcome="over_budget") -> None:
    with runtime.session_factory.begin() as session:
        session.add(
            OrderPollDiagnostic(
                order_id=order_id,
                route="福州-成都",
                query_dates="2027-02-14",
                total_quotes=3,
                eligible=2,
                in_budget=0,
                outcome=outcome,
                rejected={},
                created_at=now_utc(),
            )
        )


def _seed_snapshots(runtime, *, route="上海-北京", prices=(1000, 900)):
    base = now_utc()
    with runtime.session_factory.begin() as session:
        for idx, price in enumerate(prices):
            session.add(
                FlightPriceSnapshot(
                    route=route,
                    date="2027-03-01",
                    min_price=price,
                    flight_no=f"MU{idx}",
                    price_basis="final",
                    checked_at=base - timedelta(hours=2 - idx),
                )
            )


def _seed_pending_card(
    runtime,
    order_id: int,
    *,
    price=780,
    route="福州-成都",
    date="2027-02-14",
    flight_no="CA1001",
) -> int:
    with runtime.session_factory.begin() as session:
        event = MonitorEvent(
            event_id=f"evt-advice-{order_id}-{price}",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={
                "route": route,
                "date": date,
                "price": price,
                "flight_no": flight_no,
                "source_type": "real",
                "ticket_price": price - 130,
            },
            occurred_at=now_utc(),
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order_id,
            event_id=event.id,
            title=f"{route}：降价出现！",
            price=price,
            ticket_price=price - 130,
            airport_fee=50,
            fuel_surcharge=80,
            quantity=1,
            deadline_at=now_utc() + timedelta(minutes=15),
            status=CardStatus.PENDING,
            reasons=["低于预算"],
        )
        session.add(card)
        session.flush()
        return card.id


# ---------- 策略师 ----------


def test_strategy_plan_and_adjustment_accept_reject_flow(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    # 历史报价 850 超预算，但预算 +10% 可命中；邻近日期 650 更便宜
    _seed_offer(runtime, price=850, flight_no="CA1001")
    _seed_offer(runtime, date="2027-02-13", price=650, flight_no="MF2001")

    plan_resp = user_client.get(f"/api/orders/{order_id}/strategy-plan", headers=headers)
    assert plan_resp.status_code == 200, plan_resp.text
    plan = plan_resp.json()["plan"]
    assert plan["format"] == "wingwatch-strategy-plan-v1"
    assert plan["primary"]["budget_max"] == 800
    assert plan["current"]["candidate_count"] >= 2
    assert plan["relaxation_ladder"], "应基于 What-if 给出放宽阶梯"
    assert plan["relaxation_ladder"][0]["is_estimate"] is True
    assert plan["relaxation_ladder"][0]["patch"]
    assert plan["backups"], "应给出历史备选对比"
    assert plan["source"] == "local_model"
    assert plan["mode"] == "local"
    assert "不构成保证" in plan["disclaimer"] or "不代表未来" in plan["disclaimer"]

    created = user_client.post(
        f"/api/orders/{order_id}/strategy/proposals", headers=headers
    )
    assert created.status_code == 200, created.text
    proposal = created.json()["proposal"]
    assert proposal is not None
    assert proposal["status"] == "pending"
    assert proposal["patch"]
    assert proposal["evidence"]["is_estimate"] is True
    assert proposal["evidence"]["candidate_count"] >= 2

    # 另一用户不能看到/处理该建议
    _other_id, other_headers = _register_headers(user_client)
    assert (
        user_client.post(
            f"/api/orders/{order_id}/strategy/proposals/{proposal['id']}/accept",
            headers=other_headers,
        ).status_code
        == 404
    )

    accepted = user_client.post(
        f"/api/orders/{order_id}/strategy/proposals/{proposal['id']}/accept",
        headers=headers,
    )
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()
    assert body["accepted"] is True
    assert body["proposal"]["status"] == "accepted"
    assert body["order"]["budget_max"] == proposal["patch"]["budget_max"]
    assert body["changes"]
    # 采纳后审计回写 adopted=True
    row = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    inv = next(i for i in row if i["id"] == proposal["invocation_id"])
    assert inv["purpose"] == "strategy_adjustment"
    assert inv["adopted"] is True

    # 再次生成另一条（若还有不同建议）并拒绝：不改单、状态 rejected
    with runtime.session_factory.begin() as session:
        old = session.scalars(
            select(AIStrategyProposal).where(AIStrategyProposal.order_id == order_id)
        ).all()
        assert [item.status for item in old] == ["accepted"]
    # 预算已变为 880，再生成一条调整建议（可能存在也可能证据不足）
    second = user_client.post(
        f"/api/orders/{order_id}/strategy/proposals", headers=headers
    ).json()["proposal"]
    if second is not None:
        rejected = user_client.post(
            f"/api/orders/{order_id}/strategy/proposals/{second['id']}/reject",
            headers=headers,
        )
        assert rejected.status_code == 200, rejected.text
        assert rejected.json()["proposal"]["status"] == "rejected"
        assert rejected.json()["accepted"] is False


def test_strategy_apply_option_updates_order_and_marks_adopted(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    _seed_offer(runtime, price=850, flight_no="CA1001")
    plan = user_client.get(f"/api/orders/{order_id}/strategy-plan", headers=headers).json()["plan"]
    option = plan["relaxation_ladder"][0]
    assert option["id"] == "budget_up_10"
    applied = user_client.post(
        f"/api/orders/{order_id}/strategy/plan/apply",
        json={"option_id": option["id"]},
        headers=headers,
    )
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["accepted"] is True
    assert body["proposal"]["status"] == "accepted"
    assert body["order"]["budget_max"] == 880
    assert body["changes"]["budget_max"] == [800, 880]
    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    row = next(i for i in invocations if i["purpose"] == "strategy_adjustment")
    assert row["adopted"] is True
    # 重复采纳同一项已不在当前策略中 -> 409，不重复改单
    again = user_client.post(
        f"/api/orders/{order_id}/strategy/plan/apply",
        json={"option_id": option["id"]},
        headers=headers,
    )
    assert again.status_code == 409
    # 非本人不可应用
    _other, other_headers = _register_headers(user_client)
    assert (
        user_client.post(
            f"/api/orders/{order_id}/strategy/plan/apply",
            json={"option_id": "budget_up_5"},
            headers=other_headers,
        ).status_code
        == 404
    )


def test_strategy_plan_cloud_narration_and_number_guardrail(runtime):
    now = now_utc()
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id="u_strategy_cloud",
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="福州-成都",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=800,
            valid_until=now + timedelta(days=7),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    _seed_offer(runtime, price=850)
    good = FakeLLM(
        {
            "headline": "福州-成都预算 800 的盯守策略",
            "summary": "近 14 天有候选报价，可按放宽阶梯考虑预算调整；是否改单由你确认。",
            "option_notes": [{"id": "budget_up_10", "note": "历史估算可命中"}],
        }
    )
    svc = runtime.watch_strategy
    svc._llm = good
    plan = svc.build_plan(order_id, use_cloud=True, user_id="u_strategy_cloud")
    assert good.calls == 1
    assert plan["source"] == "cloud_llm"
    assert plan["mode"] == "cloud"
    assert plan["summary"].startswith("近 14 天")
    bad = FakeLLM(
        {
            "headline": "今日最低价 9999",
            "summary": "已经帮你用 8888 锁定机票",
            "option_notes": [],
        }
    )
    svc._llm = bad
    plan_bad = svc.build_plan(order_id, use_cloud=True, user_id="u_strategy_cloud")
    assert plan_bad["mode"] == "fallback"
    assert "事实之外的数字" in plan_bad["fallback_reason"]
    assert "9999" not in plan_bad["headline"]
    # 仅本地 AI：不调用云端
    runtime.ai_policy.set("u_strategy_cloud", cloud_ai_enabled=False)
    calls_before = good.calls
    svc._llm = good
    local_plan = svc.build_plan(order_id, use_cloud=True, user_id="u_strategy_cloud")
    assert good.calls == calls_before
    assert local_plan["mode"] == "local"
    assert "仅本地 AI" in (local_plan["fallback_reason"] or "")


# ---------- 购买顾问 ----------


def test_purchase_advice_endpoint_grounded_and_scoped(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    _seed_offer(runtime, price=850, flight_no="CA1001")
    _seed_offer(runtime, date="2027-02-13", price=650, flight_no="MF2001")
    card_id = _seed_pending_card(runtime, order_id, price=780)
    resp = user_client.get(
        f"/api/orders/{order_id}/purchase-advice?card_id={card_id}", headers=headers
    )
    assert resp.status_code == 200, resp.text
    advice = resp.json()["advice"]
    assert advice["format"] == "wingwatch-purchase-advice-v1"
    assert advice["card_id"] == card_id
    assert advice["recommendation"] in ("buy_now", "compare", "wait", "watch", "insufficient")
    assert advice["headline"]
    assert advice["reasons"]
    assert advice["risks"]
    assert advice["disclaimer"]
    assert advice["source"] in ("local_model", "cloud_llm")
    assert advice["mode"] in ("local", "fallback", "cloud")
    # 历史备选与价格对比
    assert advice["alternatives"]
    assert any(item["delta_vs_card"] is not None for item in advice["alternatives"])
    assert advice["price_vs_budget"]["budget_max"] == 800
    assert advice["price_vs_budget"]["within_budget"] is True
    # 审计 purpose=purchase_advice
    invocations = runtime.ai_audit.list_invocations(user_id=user_id)["invocations"]
    row = next(i for i in invocations if i["purpose"] == "purchase_advice")
    assert row["order_id"] == order_id
    assert row["checks_passed"] is True

    _other, other_headers = _register_headers(user_client)
    assert (
        user_client.get(
            f"/api/orders/{order_id}/purchase-advice", headers=other_headers
        ).status_code
        == 404
    )


# ---------- 事件驱动 AI 值守回合 ----------


def test_watch_round_strategy_proposal_silent_then_room_api(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    _seed_offer(runtime, price=850, flight_no="CA1001")
    _seed_diagnostic(runtime, order_id, outcome="over_budget")

    # 手动触发值守回合：连续未命中 + 有历史放宽 → 生成待确认策略建议
    resp = user_client.post(
        "/api/ai/watch/run", json={"order_id": order_id}, headers=headers
    )
    assert resp.status_code == 200, resp.text
    log = resp.json()["log"]
    assert log["action"] == "strategy_proposal"
    assert log["trigger"] == "manual"
    assert log["mode"] == "local"
    assert log["detail"]["strategy_proposal_id"]
    assert log["detail"]["consecutive_no_hit"] >= 1
    proposal_id = log["detail"]["strategy_proposal_id"]
    with runtime.session_factory() as session:
        prop = session.get(AIStrategyProposal, proposal_id)
        assert prop is not None and prop.status == "pending"
        assert prop.order_id == order_id

    # 已有待确认策略建议时再次值守：静默观察，不重复生成建议
    logs = user_client.post(
        "/api/ai/watch/run", json={"order_id": order_id}, headers=headers
    ).json()["log"]
    assert logs["action"] == "silent"
    assert logs["summary"].startswith("暂不打扰")

    listing = user_client.get(
        f"/api/ai/watch/logs?order_id={order_id}", headers=headers
    ).json()["logs"]
    assert [row["action"] for row in listing[:2]] == ["silent", "strategy_proposal"]
    pending = user_client.get(
        f"/api/orders/{order_id}/strategy/proposals?status=pending", headers=headers
    ).json()["proposals"]
    assert len(pending) == 1

    # 管理端 AI 值守室
    room = user_client.get("/api/ai/watch/room", headers=runtime_admin_headers(runtime))
    assert room.status_code == 200, room.text
    room_body = room.json()
    assert room_body["stats"]["total_rounds"] >= 2
    assert room_body["stats"]["strategy_proposals"]["pending"] >= 1
    assert room_body["logs"]
    assert room_body["proposals"]
    assert room_body["audit"]["total"] >= 1


def runtime_admin_headers(runtime) -> dict:
    return {"X-Admin-Token": runtime.settings.admin_token}


def test_watch_round_card_advice_and_hooks(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    card_id = _seed_pending_card(runtime, order_id, price=780)
    # 卡片命中后的值守回合：必须记录 card_advice，不沉默
    log = runtime.ai_watch.on_card_hit(order_id, card_id)
    assert log is not None
    assert log["action"] == "card_advice"
    assert log["trigger"] == "hit"
    assert log["detail"]["pending_cards"] == 1
    assert log["detail"]["source"] == "local_model"


def test_watch_round_cloud_decide_guardrail_and_fallback(runtime):
    now = now_utc()
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id="u_watch_cloud",
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="上海-北京",
            conditions={"route": "上海-北京", "date": "2027-03-01"},
            quantity=1,
            budget_max=800,
            valid_until=now + timedelta(days=7),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    # 两次快照：1000 → 900（-10%），本地会判断 notify；云端可决定静默
    _seed_snapshots(runtime, route="上海-北京", prices=(1000, 900))
    good = FakeLLM(
        {
            "action": "silent",
            "summary": "价格虽有下降但仍高于预算，暂不打扰",
            "reason": "用户明确要求按预算提醒",
            "notify_title": "",
            "notify_body": "",
        }
    )
    svc = AIWatchService(
        runtime.session_factory,
        runtime.settings,
        notifier=runtime.notifier,
        ws_notifier=runtime.ws_notifier,
        forecast=runtime.forecast,
        wait_insight=runtime.wait_insight,
        strategy=runtime.watch_strategy,
        advisor=runtime.purchase_advisor,
        llm=good,
        audit=runtime.ai_audit,
        ai_policy=runtime.ai_policy,
    )
    log = svc.evaluate_order(order_id, trigger="poll")
    assert good.calls == 1
    assert log["action"] == "silent"
    assert log["mode"] == "cloud"
    assert "暂不打扰" in log["summary"]
    row = next(
        i
        for i in runtime.ai_audit.list_invocations(user_id="u_watch_cloud")["invocations"]
        if i["purpose"] == "watch_round"
    )
    assert row["mode"] == "cloud"
    assert row["checks_passed"] is True

    # 云端输出事实之外的数字：被护栏拒绝并回退本地 notify
    bad = FakeLLM(
        {
            "action": "notify",
            "summary": "已经降到 9999 元，快买！",
            "reason": "编造数字",
            "notify_title": "降到 9999",
            "notify_body": "已锁定 8888",
        }
    )
    svc._llm = bad
    with runtime.session_factory.begin() as session:
        order2 = make_order(
            user_id="u_watch_cloud",
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="广州-杭州",
            conditions={"route": "广州-杭州", "date": "2027-04-01"},
            quantity=1,
            budget_max=600,
            valid_until=now + timedelta(days=7),
        )
        session.add(order2)
        session.flush()
        order2_id = order2.id
    _seed_snapshots(runtime, route="广州-杭州", prices=(1000, 900))
    log2 = svc.evaluate_order(order2_id, trigger="poll")
    assert bad.calls == 1
    assert log2["action"] == "notify"
    assert log2["mode"] == "fallback"
    assert "事实之外的数字" in (log2["fallback_reason"] or "")
    assert "9999" not in log2["summary"]
    assert "9999" not in (log2["detail"].get("notify_title") or "")


def test_watch_tick_rate_limit_and_local_policy(runtime, session_factory):
    # 使用 runtime 构造一个用户与蹲守单，验证 tick 会评估并在冷却期内不重复评估
    user_id, _secret = runtime.user_service.register()
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id=user_id,
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="深圳-西安",
            conditions={"route": "深圳-西安", "date": "2027-05-01"},
            quantity=1,
            budget_max=700,
            valid_until=now_utc() + timedelta(days=7),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    svc = AIWatchService(
        session_factory,
        runtime.settings,
        forecast=runtime.forecast,
        wait_insight=runtime.wait_insight,
        strategy=runtime.watch_strategy,
        audit=runtime.ai_audit,
        ai_policy=runtime.ai_policy,
    )
    stats = svc.tick()
    assert stats["evaluated"] == 1
    assert stats["silent"] == 1
    with session_factory() as session:
        rows = session.scalars(
            select(AIWatchLog).where(AIWatchLog.order_id == order_id)
        ).all()
        assert len(rows) == 1
        assert rows[0].action == "silent"
        assert rows[0].trigger == "sweep"
    # 冷却期内再次 tick：不重复评估
    stats2 = svc.tick()
    assert stats2["evaluated"] == 0


# ---------- AI 主导软性决策 / 云端优先策略 / 主导率指标 ----------


def test_strategy_plan_api_uses_cloud_ai_by_default(user_client, runtime):
    user_id, headers = _register_headers(user_client)
    order = _create_flight_order(user_client, headers, budget=800)
    order_id = order["id"]
    _seed_offer(runtime, price=850)
    good = FakeLLM(
        {
            "headline": "福州-成都预算 800 的盯守策略",
            "summary": "近 14 天有候选报价，可按放宽阶梯考虑预算调整；是否改单由你确认。",
            "option_notes": [{"id": "budget_up_10", "note": "历史估算可命中"}],
        }
    )
    runtime.watch_strategy._llm = good
    resp = user_client.get(f"/api/orders/{order_id}/strategy-plan", headers=headers)
    assert resp.status_code == 200, resp.text
    plan = resp.json()["plan"]
    assert good.calls == 1
    assert plan["source"] == "cloud_llm"
    assert plan["mode"] == "cloud"
    assert plan["headline"].startswith("福州-成都预算 800")


def test_cloud_watch_can_notify_on_near_budget_signal_when_local_silent(runtime):
    now = now_utc()
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id="u_watch_near",
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            target="成都-北京",
            conditions={"route": "成都-北京", "date": "2027-03-01"},
            quantity=1,
            budget_max=800,
            valid_until=now + timedelta(days=7),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    _seed_snapshots(runtime, route="成都-北京", prices=(850,))
    good = FakeLLM(
        {
            "action": "notify",
            "signal": "near_budget",
            "summary": "同航线最低价 ¥850 仅比预算 ¥800 高 ¥50，是否考虑放宽预算？",
            "reason": "near_budget 信号显示价格已接近预算",
            "notify_title": "接近预算：成都-北京",
            "notify_body": "最低价 ¥850，仅高于预算 ¥800 共 50 元；尚未命中，是否调整由你决定。",
        }
    )
    svc = AIWatchService(
        runtime.session_factory,
        runtime.settings,
        notifier=runtime.notifier,
        ws_notifier=runtime.ws_notifier,
        forecast=runtime.forecast,
        wait_insight=runtime.wait_insight,
        strategy=runtime.watch_strategy,
        advisor=runtime.purchase_advisor,
        llm=good,
        audit=runtime.ai_audit,
        ai_policy=runtime.ai_policy,
    )
    log = svc.evaluate_order(order_id, trigger="poll")
    assert good.calls == 1
    assert log["action"] == "notify"
    assert log["mode"] == "cloud"
    assert log["signal"] == "near_budget"
    assert log["local_action"] == "silent"
    assert "850" in log["summary"] and "放宽预算" in log["summary"]
    row = next(
        i
        for i in runtime.ai_audit.list_invocations(user_id="u_watch_near")["invocations"]
        if i["purpose"] == "watch_round"
    )
    assert row["mode"] == "cloud"
    assert row["checks_passed"] is True
    assert row["detail"]["local_action"] == "silent"
    assert row["detail"]["signal"] == "near_budget"


def test_cloud_watch_strategy_clarify_and_signal_guardrails(runtime):
    now = now_utc()

    def _make(user_id: str, target: str, route: str, date: str):
        with runtime.session_factory.begin() as session:
            order = make_order(
                user_id=user_id,
                category=OrderCategory.FLIGHT,
                status=OrderStatus.WATCHING,
                target=target,
                conditions={"route": route, "date": date},
                quantity=1,
                budget_max=800,
                valid_until=now + timedelta(days=7),
            )
            session.add(order)
            session.flush()
            return order.id

    svc = AIWatchService(
        runtime.session_factory,
        runtime.settings,
        notifier=runtime.notifier,
        ws_notifier=runtime.ws_notifier,
        forecast=runtime.forecast,
        wait_insight=runtime.wait_insight,
        strategy=runtime.watch_strategy,
        advisor=runtime.purchase_advisor,
        llm=None,
        audit=runtime.ai_audit,
        ai_policy=runtime.ai_policy,
    )
    # 1) 云端在 local 沉默时自主选择 strategy_proposal（有 strategy_candidate 信号）
    order_strategy = _make("u_watch_ai2", "福州-成都", "福州-成都", "2027-02-14")
    _seed_offer(runtime, price=850)
    svc._llm = FakeLLM(
        {
            "action": "strategy_proposal",
            "signal": "strategy_candidate",
            "summary": "历史候选显示放宽预算可能有更多命中，是否看看建议？",
            "reason": "signals.strategy_candidate 存在且尚无待确认策略",
            "notify_title": "",
            "notify_body": "",
        }
    )
    log_strategy = svc.evaluate_order(order_strategy, trigger="poll")
    assert log_strategy["action"] == "strategy_proposal"
    assert log_strategy["mode"] == "cloud"
    assert log_strategy["local_action"] == "silent"
    assert log_strategy["signal"] == "strategy_candidate"
    assert log_strategy["strategy_proposal"] is not None
    assert log_strategy["strategy_proposal"]["status"] == "pending"

    # 2) 云端可提出澄清问题（记入值守日志，不冒充已执行的交易动作）
    order_clarify = _make("u_watch_ai2", "南京-重庆", "南京-重庆", "2027-03-02")
    svc._llm = FakeLLM(
        {
            "action": "clarify",
            "signal": "",
            "summary": "你更在意价格更低，还是出发时段更合适？",
            "reason": "当前没有可提醒的价格变化，但可先确认偏好",
            "notify_title": "",
            "notify_body": "",
        }
    )
    log_clarify = svc.evaluate_order(order_clarify, trigger="poll")
    assert log_clarify["action"] == "clarify"
    assert log_clarify["mode"] == "cloud"
    assert log_clarify["local_action"] == "silent"
    assert svc.ops_stats()["clarify_rounds"] >= 1

    # 3) 云端无事实信号却选择 notify：护栏拒绝并回退本地 silent
    order_bad = _make("u_watch_ai3", "厦门-长沙", "厦门-长沙", "2027-03-03")
    svc._llm = FakeLLM(
        {
            "action": "notify",
            "signal": "",
            "summary": "价格有变化，建议关注",
            "reason": "主理想提醒",
            "notify_title": "提醒",
            "notify_body": "看看最新价格",
        }
    )
    log_bad = svc.evaluate_order(order_bad, trigger="poll")
    assert log_bad["action"] == "silent"
    assert log_bad["mode"] == "fallback"
    assert "缺少有效的事实信号" in (log_bad["fallback_reason"] or "")
    row = next(
        i
        for i in runtime.ai_audit.list_invocations(user_id="u_watch_ai3")["invocations"]
        if i["purpose"] == "watch_round"
    )
    assert row["mode"] == "fallback"
    assert row["checks_passed"] is False

    # 4) 云端在没有待确认决策卡时选择 card_advice：同样被护栏拒绝
    order_bad2 = _make("u_watch_ai4", "青岛-武汉", "青岛-武汉", "2027-03-04")
    svc._llm = FakeLLM(
        {
            "action": "card_advice",
            "signal": "",
            "summary": "已命中，请查看决策卡",
            "reason": "主理想提醒",
            "notify_title": "",
            "notify_body": "",
        }
    )
    log_bad2 = svc.evaluate_order(order_bad2, trigger="poll")
    assert log_bad2["action"] == "silent"
    assert log_bad2["mode"] == "fallback"
    assert "没有待确认决策卡" in (log_bad2["fallback_reason"] or "")


def test_ai_dominance_metrics_and_default_assist_api(user_client, runtime):
    user_id, headers = _register_headers(user_client)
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

    runtime.ai_watch._llm = FakeLLM(
        {
            "action": "silent",
            "signal": "",
            "summary": "暂无新变化，静默观察",
            "reason": "没有可提醒的事实信号",
            "notify_title": "",
            "notify_body": "",
        }
    )
    run = user_client.post("/api/ai/watch/run", json={"order_id": order_id}, headers=headers)
    assert run.status_code == 200, run.text
    log = run.json()["log"]
    assert log["mode"] == "cloud"
    assert log["action"] == "silent"
    actions = user_client.get("/api/ai/actions", headers=headers).json()["actions"]
    assert any(a["action_type"] == "watch_plan_digest" for a in actions)

    ops = user_client.get("/api/ai/ops", headers=runtime_admin_headers(runtime)).json()
    dom = ops["dominance"]
    assert dom["format"] == "wingwatch-ai-dominance-v1"
    assert dom["components"]["watch_decision_share"] == 1.0
    assert dom["components"]["assist_autonomy_share"] == 1.0
    assert dom["components"]["ai_touch_share"] == 1.0
    assert dom["components"]["auto_action_coverage"] == 1.0
    assert dom["components"]["proposal_acceptance_rate"] == 0.0
    assert dom["composite_rate"] == 0.85
    assert dom["level"] == "high"
    assert dom["inputs"]["watch_rounds_cloud"] == 1

    room = user_client.get(
        "/api/ai/watch/room", headers=runtime_admin_headers(runtime)
    ).json()
    assert room["dominance"]["composite_rate"] == 0.85
    assert room["stats"]["cloud_rounds"] >= 1
    assert room["stats"]["ai_decision_share"] == 1.0

    # 显式切回只提醒档位：可关闭自主动作
    patched = user_client.patch(
        f"/api/orders/{order_id}/autonomy", json={"ai_autonomy": "advise"}, headers=headers
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["order"]["ai_autonomy"] == "advise"
