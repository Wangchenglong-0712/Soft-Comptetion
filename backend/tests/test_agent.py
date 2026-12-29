# -*- coding: utf-8 -*-
"""AI 智能体编排测试（零网络）：工具调用协议、离线规划、云端循环、护栏、确认闭环与隔离。"""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.runtime import build_runtime
from app.services.llm_client import DeepSeekClient, LLMError


class ScriptedLLM:
    """按脚本返回 tool_calls / content 的假模型（记录每次请求消息与工具 schema）。"""

    model = "fake-tool-llm"

    def __init__(self, script):
        self.script = list(script)
        self.calls: list[dict] = []

    def chat_with_tools(self, messages, tools=None, temperature=0.1):
        self.calls.append({"messages": [dict(m) for m in messages], "tools": list(tools or [])})
        if not self.script:
            raise LLMError("script exhausted")
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _tool_call(call_id: str, name: str, arguments: dict) -> dict:
    return {
        "content": "",
        "tool_calls": [{"id": call_id, "name": name, "arguments": arguments}],
        "finish_reason": "tool_calls",
    }


def _final(content: str) -> dict:
    return {"content": content, "tool_calls": [], "finish_reason": "stop"}


def _register(client) -> tuple[dict, dict]:
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _create_watching_order(client, headers, text="帮我蹲2月14日福州到成都的晚班机票，预算800，两张") -> dict:
    spec = client.post("/api/orders/parse", json={"text": text}, headers=headers).json()["spec"]
    spec["user_id"] = headers["X-User-Id"]
    spec["conditions"]["live_only"] = "true"
    order = client.post("/api/orders", json=spec, headers=headers).json()["order"]
    client.post(f"/api/orders/{order['id']}/activate", headers=headers)
    return order


# ---------- 1. LLM 工具调用协议 ----------


def test_deepseek_client_chat_with_tools_request_and_parsing():
    captured = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "list_orders",
                                        "arguments": json.dumps({"status": "active"}),
                                    },
                                }
                            ],
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            },
        )

    settings = Settings(deepseek_api_key="sk-test", deepseek_base_url="http://testserver")
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    client = DeepSeekClient(settings, http)
    messages = [{"role": "user", "content": "我的委托"}]
    tools = [{"type": "function", "function": {"name": "list_orders", "parameters": {}}}]
    result = client.chat_with_tools(messages, tools)
    assert result["content"] == ""
    assert result["tool_calls"] == [
        {"id": "call_1", "name": "list_orders", "arguments": {"status": "active"}}
    ]
    body = json.loads(captured[0].content)
    assert body["model"] == settings.deepseek_model
    assert body["tool_choice"] == "auto"
    assert body["tools"] == tools
    assert captured[0].headers["Authorization"] == "Bearer sk-test"

    # 非法 JSON 参数的容错与 HTTP 失败抛出 LLMError
    def bad_args(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "content": "fallback",
                            "tool_calls": [
                                {
                                    "id": "call_2",
                                    "type": "function",
                                    "function": {"name": "get_order", "arguments": "not-json"},
                                }
                            ],
                        }
                    }
                ]
            },
        )

    http_bad = httpx.Client(
        transport=httpx.MockTransport(bad_args), base_url="http://testserver"
    )
    parsed = DeepSeekClient(settings, http_bad).chat_with_tools(messages, [])
    assert parsed["content"] == "fallback"
    assert parsed["tool_calls"][0]["arguments"] == {}

    def broken(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": "boom"})

    http_err = httpx.Client(transport=httpx.MockTransport(broken), base_url="http://testserver")
    with pytest.raises(LLMError):
        DeepSeekClient(settings, http_err).chat_with_tools(messages, tools)


# ---------- 2. 离线本地规划器完整闭环 ----------


def test_agent_local_offline_create_confirm_forecast_update_and_audit(user_client, runtime):
    reg, headers = _register(user_client)
    caps = user_client.get("/api/agent/capabilities").json()
    assert caps["enabled"] is True
    assert caps["mode"] == "local_planner"
    assert {item["id"] for item in caps["workflows"]} == {
        "concierge", "order_intake", "watch_review", "trip_prep"
    }
    status = user_client.get("/api/ai/status").json()
    assert "agent_orchestrator" in status["features"]
    assert status["agent"]["enabled"] is True
    assert status["agent"]["mode"] == "local_planner"

    first = user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers)
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["mode"] == "local"
    assert body["status"] == "completed"
    assert "还没有委托" in body["reply"]
    assert any(step.get("name") == "list_orders" for step in body["steps"])
    assert body["guardrails"]["passed"] is True
    session_id = body["session_id"]

    # 新委托：只生成待确认方案，确认前不落库
    created = user_client.post(
        "/api/agent/run",
        json={
            "text": "帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张",
            "session_id": session_id,
        },
        headers=headers,
    )
    assert created.status_code == 200, created.text
    run = created.json()
    assert run["status"] == "proposed"
    assert len(run["proposals"]) == 1
    proposal = run["proposals"][0]
    assert proposal["action"] == "create_order"
    assert proposal["requires_confirmation"] is True
    assert proposal["payload"]["spec"]["conditions"]["live_only"] == "true"
    assert proposal["payload"]["spec"]["conditions"]["time_pref"] == "晚"
    assert proposal["payload"]["spec"]["conditions"]["direct_only"] == "true"
    assert user_client.get(
        f"/api/orders?user_id={reg['user_id']}", headers=headers
    ).json()["orders"] == []

    confirmed = user_client.post(
        f"/api/agent/sessions/{session_id}/proposals/{proposal['proposal_id']}/confirm",
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.text
    cbody = confirmed.json()
    assert cbody["proposal"]["status"] == "confirmed"
    order = cbody["result"]["order"]
    assert order["status"] == "watching"
    assert order["target"] == "福州-成都"
    assert order["budget_max"] == 800 and order["quantity"] == 2
    assert order["conditions"]["live_only"] == "true"
    # 同一方案不能重复确认
    again = user_client.post(
        f"/api/agent/sessions/{session_id}/proposals/{proposal['proposal_id']}/confirm",
        headers=headers,
    )
    assert again.status_code == 404

    # 多轮记忆：同一会话接着问时机预测
    forecast = user_client.post(
        "/api/agent/run",
        json={"text": "预测一下时机", "session_id": session_id},
        headers=headers,
    ).json()
    assert forecast["status"] == "completed"
    assert "时机预测" in forecast["reply"]
    assert any(step.get("name") == "get_price_forecast" for step in forecast["steps"])
    assert forecast["guardrails"]["passed"] is True

    # 一句话改单：同样先生成方案，确认后才生效
    update = user_client.post(
        "/api/agent/run",
        json={"text": "把预算改成700", "session_id": session_id},
        headers=headers,
    ).json()
    assert update["status"] == "proposed"
    upd_proposal = update["proposals"][0]
    assert upd_proposal["action"] == "update_order"
    assert upd_proposal["preview"]["changes"]["budget_max"] == [800, 700]
    assert user_client.get(f"/api/orders/{order['id']}", headers=headers).json()["order"]["budget_max"] == 800
    upd_confirmed = user_client.post(
        f"/api/agent/sessions/{session_id}/proposals/{upd_proposal['proposal_id']}/confirm",
        headers=headers,
    )
    assert upd_confirmed.status_code == 200, upd_confirmed.text
    assert upd_confirmed.json()["result"]["changes"]["budget_max"] == [800, 700]
    assert user_client.get(f"/api/orders/{order['id']}", headers=headers).json()["order"]["budget_max"] == 700

    # 会话详情与 AI 审计/采纳
    detail = user_client.get(f"/api/agent/sessions/{session_id}", headers=headers).json()
    assert detail["session"]["turn_count"] == 4
    assert len(detail["runs"]) == 4
    assert detail["session"]["pending_proposals"] == []
    assert [item["status"] for item in detail["session"]["recent_actions"]] == [
        "confirmed", "confirmed"
    ]
    mine = user_client.get("/api/ai/me/invocations", headers=headers).json()
    assert any(item["purpose"] == "agent_run" and item["adopted"] is True for item in mine["invocations"])
    admin_stats = user_client.get(
        "/api/ai/stats", headers={"X-Admin-Token": runtime.settings.admin_token}
    ).json()
    assert admin_stats["by_purpose"].get("agent_run", 0) >= 4

    # 导出与删除覆盖智能体数据
    exported = user_client.get("/api/me/export", headers=headers).json()["data"]
    assert len(exported["agent_sessions"]) == 1
    assert len(exported["agent_runs"]) == 4
    deleted = user_client.request(
        "DELETE", "/api/me/data", headers=headers, json={"confirm": True}
    ).json()["deleted"]
    assert deleted["agent_sessions"] == 1
    assert deleted["agent_runs"] == 4


# ---------- 3. 云端工具调用循环、降级与护栏 ----------


def test_agent_ai_director_read_tools_strategy_purchase_watch(user_client, runtime):
    reg, headers = _register(user_client)
    payload = {
        "user_id": headers["X-User-Id"],
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
    }
    order = user_client.post("/api/orders", json=payload, headers=headers).json()["order"]
    order_id = order["id"]
    assert (
        user_client.post(f"/api/orders/{order_id}/activate", headers=headers).status_code
        == 200
    )
    runtime.ai_watch.evaluate_order(order_id, trigger="manual", allow_cloud=False)
    fake = ScriptedLLM(
        [
            _tool_call("t1", "get_strategy_plan", {"order_id": order_id}),
            _tool_call("t2", "get_purchase_advice", {"order_id": order_id}),
            _tool_call("t3", "list_watch_logs", {"order_id": order_id}),
            _final("已查看 AI 策略、购买建议与值守日志。"),
        ]
    )
    runtime.agent._llm = fake  # noqa: SLF001
    res = user_client.post(
        "/api/agent/run",
        json={"text": "看看策略、购买建议和 AI 值守日志", "order_id": order_id},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "cloud"
    assert body["status"] == "completed"
    step_names = {step.get("name") for step in body["steps"] if step.get("type") == "tool"}
    assert {"get_strategy_plan", "get_purchase_advice", "list_watch_logs"} <= step_names
    tool_names = [tool["function"]["name"] for tool in fake.calls[0]["tools"]]
    assert {"get_strategy_plan", "get_purchase_advice", "list_watch_logs"} <= set(tool_names)
    # 工具结果以 role=tool 回传给模型（包含策略/建议/值守日志事实）
    tool_messages = [
        m for m in fake.calls[-1]["messages"] if m.get("role") == "tool"
    ]
    assert len(tool_messages) == 3
    assert any("AI 已为" in str(m.get("content")) or "plan" in str(m.get("content")) for m in tool_messages)


def test_agent_cloud_tool_calling_and_guardrails(user_client, runtime):
    reg, headers = _register(user_client)
    # 云端：先调用 propose_create_order 工具，再总结答复
    fake = ScriptedLLM(
        [
            _tool_call(
                "c1",
                "propose_create_order",
                {"text": "帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张"},
            ),
            _final("已生成待确认方案，请核对后点击确认。"),
        ]
    )
    runtime.agent._llm = fake  # noqa: SLF001
    res = user_client.post(
        "/api/agent/run", json={"text": "帮我蹲明天福州飞成都的晚班直飞机票，预算800，两张"}, headers=headers
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["mode"] == "cloud"
    assert body["provider"] == "deepseek"
    assert body["model"] == "fake-tool-llm"
    assert body["status"] == "proposed"
    assert body["proposals"][0]["action"] == "create_order"
    names = [tool["function"]["name"] for tool in fake.calls[0]["tools"]]
    assert "propose_create_order" in names and "list_orders" in names
    assert "create_order_draft" not in names  # 机器人专用草稿工具不在用户端工作流中
    # 第二次请求携带 assistant tool_calls 与 tool 结果
    roles = [m["role"] for m in fake.calls[1]["messages"]]
    assert roles[-2:] == ["assistant", "tool"]
    tool_message = fake.calls[1]["messages"][-1]
    assert tool_message["name"] == "propose_create_order"
    assert json.loads(tool_message["content"])["ok"] is True

    # 云端越权承诺 + 未 grounding 的金额 → 护栏替换回复并标记 checks_passed=False
    guard_fake = ScriptedLLM(
        [
            _tool_call("g1", "list_orders", {}),
            _final("已经帮你下单，价格只要 ¥9999！"),
        ]
    )
    runtime.agent._llm = guard_fake  # noqa: SLF001
    guarded = user_client.post(
        "/api/agent/run", json={"text": "我的委托"}, headers=headers
    ).json()
    assert guarded["guardrails"]["passed"] is False
    assert "auto_action_claim" in guarded["guardrails"]["triggered"]
    assert "ungrounded_amount" in guarded["guardrails"]["triggered"]
    assert "¥9999" not in guarded["reply"]
    assert "已经帮你下单" not in guarded["reply"]
    audited = user_client.get(
        "/api/ai/invocations", headers={"X-Admin-Token": runtime.settings.admin_token}
    ).json()["invocations"]
    assert any(
        item["purpose"] == "agent_run" and item["checks_passed"] is False
        for item in audited
    )

    # 云端首步失败 → 自动降级本地规划器（带 fallback_reason）
    runtime.agent._llm = ScriptedLLM([LLMError("upstream 503")])  # noqa: SLF001
    fallback = user_client.post(
        "/api/agent/run", json={"text": "我的委托"}, headers=headers
    ).json()
    assert fallback["mode"] == "fallback"
    assert fallback["provider"] == "local"
    assert "upstream 503" in (fallback["fallback_reason"] or "")
    assert fallback["status"] == "completed"
    assert any(step.get("name") == "list_orders" for step in fallback["steps"])


# ---------- 4. 权限隔离、拒绝方案、参数校验 ----------


def test_agent_isolation_reject_and_validation(user_client, runtime):
    owner, owner_h = _register(user_client)
    other, other_h = _register(user_client)
    started = user_client.post(
        "/api/agent/run", json={"text": "我的委托"}, headers=owner_h
    ).json()
    sid = started["session_id"]
    created = user_client.post(
        "/api/agent/run",
        json={"text": "帮我蹲2月14日福州到成都的晚班机票，预算800，两张", "session_id": sid},
        headers=owner_h,
    ).json()
    pid = created["proposals"][0]["proposal_id"]

    # 他人不能读取会话/确认方案/复用会话
    assert user_client.get(f"/api/agent/sessions/{sid}", headers=other_h).status_code == 404
    assert user_client.post(
        f"/api/agent/sessions/{sid}/proposals/{pid}/confirm", headers=other_h
    ).status_code == 404
    assert user_client.post(
        "/api/agent/run", json={"text": "我的委托", "session_id": sid}, headers=other_h
    ).status_code == 404
    # 他人查询只看到自己的空数据
    other_run = user_client.post(
        "/api/agent/run", json={"text": "预测一下时机"}, headers=other_h
    ).json()
    assert "还没有" in other_run["reply"]

    # 拒绝方案：不执行、不可再确认
    rejected = user_client.post(
        f"/api/agent/sessions/{sid}/proposals/{pid}/reject", headers=owner_h
    )
    assert rejected.status_code == 200
    assert rejected.json()["proposal"]["status"] == "rejected"
    assert user_client.post(
        f"/api/agent/sessions/{sid}/proposals/{pid}/confirm", headers=owner_h
    ).status_code == 404
    assert user_client.get(
        f"/api/orders?user_id={owner['user_id']}", headers=owner_h
    ).json()["orders"] == []

    # 参数校验与工作流校验
    assert user_client.post("/api/agent/run", json={"text": "  "}, headers=owner_h).status_code == 422
    assert user_client.post(
        "/api/agent/run", json={"text": "你好", "workflow": "nope"}, headers=owner_h
    ).status_code == 422
    assert user_client.post(
        "/api/agent/run", json={"text": "你好", "user_id": other["user_id"]}, headers=owner_h
    ).status_code == 403
    # 管理员必须显式指定 user_id
    admin_only = {"X-Admin-Token": runtime.settings.admin_token}
    assert user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=admin_only).status_code == 400
    admin_run = user_client.post(
        "/api/agent/run",
        json={"text": "我的委托", "user_id": owner["user_id"]},
        headers=admin_only,
    )
    assert admin_run.status_code == 200
    # 不存在的会话
    assert user_client.post(
        "/api/agent/run",
        json={"text": "我的委托", "session_id": "ags_doesnotexist"},
        headers=owner_h,
    ).status_code == 404


def test_agent_can_be_disabled(session_factory):
    settings = Settings(
        database_url="sqlite://",
        ai_agent_enabled=False,
        background_sweeper_enabled=False,
        real_flight_enabled=False,
    )
    runtime = build_runtime(session_factory, settings=settings)
    with TestClient(create_app(runtime=runtime)) as client:
        assert client.get("/api/agent/capabilities").json()["enabled"] is False
        reg = client.post("/api/users/register").json()
        headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
        res = client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers)
        assert res.status_code == 422


# ---------- 5. 个性化清单建议（云端工具调用提案 + 确认落库） ----------


def test_agent_reminder_item_proposal_and_confirm(user_client, runtime):
    reg, headers = _register(user_client)
    order = _create_watching_order(user_client, headers)
    # 让委托成为已成交机票单，行程清单可用
    from app.enums import OrderStatus
    from app.models import DelegationOrder

    with runtime.session_factory.begin() as session:
        session.get(DelegationOrder, order["id"]).status = OrderStatus.EXECUTED

    fake = ScriptedLLM(
        [
            _tool_call(
                "r1",
                "propose_reminder_item",
                {"order_id": order["id"], "title": "转换插头", "note": "国际航班设备充电需要"},
            ),
            _final("发现你的清单还缺转换插头，已生成待确认建议。"),
        ]
    )
    runtime.agent._llm = fake  # noqa: SLF001
    res = user_client.post(
        "/api/agent/run",
        json={"text": "帮我看看出行清单还缺什么", "workflow": "trip_prep"},
        headers=headers,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["workflow"] == "trip_prep"
    assert body["status"] == "proposed"
    proposal = body["proposals"][0]
    assert proposal["action"] == "add_reminder_item"
    assert proposal["preview"]["title"] == "转换插头"
    # 确认前清单里没有
    reminder_before = user_client.get(f"/api/orders/{order['id']}/reminders", headers=headers).json()["reminder"]
    assert all(item["title"] != "转换插头" for item in reminder_before["items"])
    confirmed = user_client.post(
        f"/api/agent/sessions/{body['session_id']}/proposals/{proposal['proposal_id']}/confirm",
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.text
    reminder_after = user_client.get(f"/api/orders/{order['id']}/reminders", headers=headers).json()["reminder"]
    assert any(item["title"] == "转换插头" for item in reminder_after["items"])


# ---------- 7. 取消 / 开始盯守 / 搭子共识提案与待确认决策卡 ----------


def test_agent_cancel_activate_share_consensus_and_pending_cards(user_client, runtime):
    owner, owner_h = _register(user_client)
    member, member_h = _register(user_client)

    # 草稿 → 智能体只生成「开始盯守」待确认方案，确认后才激活
    spec = user_client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲2月14日福州到成都的晚班机票，预算800，两张"},
        headers=owner_h,
    ).json()["spec"]
    spec["user_id"] = owner["user_id"]
    spec["conditions"]["live_only"] = "true"
    draft = user_client.post("/api/orders", json=spec, headers=owner_h).json()["order"]
    assert draft["status"] == "draft"
    act = user_client.post(
        "/api/agent/run", json={"text": f"开始盯 #{draft['id']}"}, headers=owner_h
    ).json()
    assert act["status"] == "proposed"
    act_p = act["proposals"][0]
    assert act_p["action"] == "activate_order"
    assert user_client.get(f"/api/orders/{draft['id']}", headers=owner_h).json()["order"]["status"] == "draft"
    act_confirmed = user_client.post(
        f"/api/agent/sessions/{act['session_id']}/proposals/{act_p['proposal_id']}/confirm",
        headers=owner_h,
    )
    assert act_confirmed.status_code == 200, act_confirmed.text
    assert act_confirmed.json()["result"]["order"]["status"] == "watching"

    # 退改签/取消：先生成待确认方案，确认后才取消
    cancel = user_client.post(
        "/api/agent/run", json={"text": f"帮我取消 #{draft['id']}"}, headers=owner_h
    ).json()
    assert cancel["status"] == "proposed"
    cancel_p = cancel["proposals"][0]
    assert cancel_p["action"] == "cancel_order"
    assert user_client.get(f"/api/orders/{draft['id']}", headers=owner_h).json()["order"]["status"] == "watching"
    cancel_confirmed = user_client.post(
        f"/api/agent/sessions/{cancel['session_id']}/proposals/{cancel_p['proposal_id']}/confirm",
        headers=owner_h,
    )
    assert cancel_confirmed.status_code == 200, cancel_confirmed.text
    assert cancel_confirmed.json()["result"]["order"]["status"] == "cancelled"

    # 搭子共享共识：智能体读取共识并生成改单方案，确认后应用
    order = _create_watching_order(user_client, owner_h, "帮我蹲2月16日福州到成都的晚班机票，预算800，两张")
    share = user_client.post(f"/api/orders/{order['id']}/share", headers=owner_h).json()["share"]
    joined = user_client.post(
        "/api/shares/join",
        json={"code": share["code"], "display_name": "小王", "preferences": {"budget_max": 650, "direct_only": True}},
        headers=member_h,
    )
    assert joined.status_code == 200, joined.text
    share_apply = user_client.post(
        "/api/agent/run", json={"text": "按搭子共识改单"}, headers=owner_h
    ).json()
    assert share_apply["status"] == "proposed"
    share_p = share_apply["proposals"][0]
    assert share_p["action"] == "apply_share_consensus"
    assert share_p["preview"]["consensus"]["budget_max"] == 650
    applied = user_client.post(
        f"/api/agent/sessions/{share_apply['session_id']}/proposals/{share_p['proposal_id']}/confirm",
        headers=owner_h,
    )
    assert applied.status_code == 200, applied.text
    assert applied.json()["result"]["order"]["budget_max"] == 650
    assert applied.json()["result"]["changes"]["budget_max"] == [800, 650]

    # 待确认决策卡：只读列出，绝不由 AI 确认；且仅本人可见
    from datetime import timedelta

    from app.enums import CardStatus, EventChannel, EventSource, EventType
    from app.models import DecisionCard, MonitorEvent
    from app.services.clock import now_utc

    with runtime.session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-agent-card-1",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"route": "福州-成都", "price": 620, "quantity": 2, "date": "2027-02-16"},
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order["id"],
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=620,
            quantity=2,
            deadline_at=now_utc() + timedelta(minutes=12),
            status=CardStatus.PENDING,
            reasons=["来源是官方渠道"],
        )
        session.add(card)
        session.flush()
        card_id = card.id
    cards_run = user_client.post(
        "/api/agent/run", json={"text": "有决策卡要确认吗"}, headers=owner_h
    ).json()
    assert "决策卡" in cards_run["reply"]
    assert "620" in cards_run["reply"]
    assert any(step.get("name") == "list_pending_cards" for step in cards_run["steps"])
    # AI 不能确认卡片：卡片仍为 pending
    with runtime.session_factory() as session:
        assert session.get(DecisionCard, card_id).status is CardStatus.PENDING
    other_cards = user_client.post(
        "/api/agent/run", json={"text": "有决策卡要确认吗"}, headers=member_h
    ).json()
    assert "620" not in other_cards["reply"]


# ---------- 6. 飞书机器人自然语言走智能体 ----------


def test_channel_bot_uses_agent_for_natural_language(user_client):
    reg, headers = _register(user_client)
    code = user_client.post("/api/me/channel-bindings/feishu/code", headers=headers).json()[
        "binding_code"
    ]["code"]

    def event(text: str, open_id: str = "ou_agent_test", message_id: str = "om_agent_1") -> dict:
        return {
            "header": {"event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_id": {"open_id": open_id}},
                "message": {
                    "message_id": message_id,
                    "message_type": "text",
                    "content": json.dumps({"text": text}, ensure_ascii=False),
                },
            },
        }

    user_client.post("/api/bots/feishu/events", json=event(f"绑定 {code}", message_id="om_b0"))
    created = user_client.post(
        "/api/bots/feishu/events",
        json=event("帮我蹲明天福州飞成都的晚班机票，预算800，两张", message_id="om_b1"),
    ).json()
    assert "已创建委托草稿 #" in created["reply"], created
    order_id = int(created["reply"].split("#")[1].split("：")[0])
    user_client.post("/api/bots/feishu/events", json=event(f"确认 {order_id}", message_id="om_b2"))
    forecast = user_client.post(
        "/api/bots/feishu/events",
        json=event("预测一下时机", message_id="om_b3"),
    ).json()
    assert "时机预测" in forecast["reply"], forecast
    # 智能体会话按飞书 open_id 持久化（可审计）
    with user_client.app.state.runtime.session_factory() as session:
        from sqlalchemy import select
        from app.models import AgentRun, AgentSession

        sessions = list(
            session.scalars(
                select(AgentSession).where(AgentSession.user_id == reg["user_id"])
            ).all()
        )
        assert sessions and sessions[0].channel == "feishu"
        runs = list(
            session.scalars(
                select(AgentRun).where(AgentRun.session_id == sessions[0].session_id)
            ).all()
        )
        assert len(runs) >= 2
