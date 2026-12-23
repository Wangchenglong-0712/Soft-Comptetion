"""AI 运营面板测试：审计延迟分位/按用途分解/近 7 日趋势、智能体运行统计、权限与配额。"""

from __future__ import annotations

from app.services.clock import now_utc

from test_shared_delegation import _register


def test_ai_audit_stats_exposes_latency_purpose_and_daily_breakdown(runtime, client, user_client):
    _reg, headers = _register(user_client)
    # 产生一组真实 AI 调用：本地预测（local）+ 智能体运行（local）
    user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers)
    # 直接注入不同模式/状态/耗时样本，验证统计聚合
    runtime.ai_audit.record(
        purpose="daily_brief",
        provider="deepseek",
        model="mock",
        mode="cloud",
        status="ok",
        latency_ms=120,
        user_id=_reg["user_id"],
        adopted=True,
        checks_passed=True,
    )
    runtime.ai_audit.record(
        purpose="decision_explain",
        provider="local",
        model="local-explain-v1",
        mode="fallback",
        status="fallback",
        latency_ms=40,
        user_id=_reg["user_id"],
        checks_passed=False,
    )
    runtime.ai_audit.record(
        purpose="payment_proof_verify",
        provider="vision",
        model="mock-vision",
        mode="cloud",
        status="ok",
        latency_ms=260,
        user_id=_reg["user_id"],
        checks_passed=True,
    )
    stats = runtime.ai_audit.stats()
    assert stats["total"] >= 4
    assert stats["by_mode"]["cloud"] >= 2
    assert stats["by_mode"]["fallback"] >= 1
    assert stats["checks_failed"] >= 1
    assert 0 < stats["fallback_rate"] <= 1
    assert 0 < stats["cloud_share"] <= 1
    assert stats["latency_ms"]["max"] >= 260
    assert stats["latency_ms"]["p95"] >= 0
    assert stats["purpose_detail"]["payment_proof_verify"]["count"] == 1
    assert stats["purpose_detail"]["payment_proof_verify"]["avg_latency_ms"] == 260.0
    assert stats["purpose_detail"]["decision_explain"]["fallback"] == 1
    assert stats["purpose_detail"]["decision_explain"]["checks_failed"] == 1
    assert stats["by_status"].get("ok", 0) >= 1
    assert any(day["total"] >= 1 for day in stats["by_day"])


def test_ai_ops_endpoint_aggregates_audit_agent_and_requires_admin(client, user_client, runtime):
    # 非管理员不可访问
    assert user_client.get("/api/ai/ops").status_code == 401
    reg, headers = _register(user_client)
    run = user_client.post(
        "/api/agent/run", json={"text": "我上次福州飞成都的委托是什么"}, headers=headers
    )
    assert run.status_code == 200
    # 一次确认 + 一次拒绝，验证真实用户反馈回流到运营指标
    proposal = user_client.post(
        "/api/agent/run",
        json={"text": "帮我蹲明天福州飞成都 预算800 两张"},
        headers=headers,
    ).json()
    sid = proposal["session_id"]
    pid = proposal["proposals"][0]["proposal_id"]
    assert (
        user_client.post(
            f"/api/agent/sessions/{sid}/proposals/{pid}/confirm", headers=headers
        ).status_code
        == 200
    )
    second = user_client.post(
        "/api/agent/run",
        json={"text": "帮我蹲明天上海飞北京 预算900 一张"},
        headers=headers,
    ).json()
    sid2 = second["session_id"]
    pid2 = second["proposals"][0]["proposal_id"]
    assert (
        user_client.post(
            f"/api/agent/sessions/{sid2}/proposals/{pid2}/reject", headers=headers
        ).status_code
        == 200
    )
    # 低置信度/含糊输入不硬猜，返回澄清追问
    vague = user_client.post(
        "/api/agent/run", json={"text": "算了我先想想"}, headers=headers
    ).json()
    assert vague["status"] == "needs_input"
    assert vague["clarification"]["needs_input"] is True
    assert vague["clarification"]["questions"]
    assert "没听懂" in vague["reply"]

    ops = client.get("/api/ai/ops")
    assert ops.status_code == 200, ops.text
    body = ops.json()
    assert "audit" in body and "agent" in body and "quota" in body
    assert body["quota"]["daily_cloud_call_limit"] == runtime.settings.ai_daily_cloud_call_limit
    agent = body["agent"]
    assert agent["total_sessions"] >= 1
    assert agent["total_runs"] >= 4
    assert agent["by_mode"].get("local", 0) >= 4
    assert agent["tool_usage"].get("search_my_history", 0) >= 1
    assert any(t["name"] == "search_my_history" for t in agent["top_tools"])
    assert "guardrail_blocked_rate" in agent
    assert "latency_ms" in agent
    feedback = agent["proposal_feedback"]
    assert feedback["confirmed"] >= 1 and feedback["rejected"] >= 1
    assert feedback["decided_total"] >= 2
    assert 0 < feedback["confirmation_rate"] <= 1
    assert agent["clarification_runs"] >= 1
    assert body["features"]["payment_proof_ai"]["enabled"] is True
    assert body["features"]["share_mediator"]["enabled"] is True
    assert body["features"]["history_memory"]["cloud_calls"] is False
    # 单用户统计接口也包含新字段
    mine = user_client.get("/api/ai/me/invocations", headers=headers).json()
    assert "latency_ms" in mine["stats"]
    assert "purpose_detail" in mine["stats"]
    assert mine["stats"]["by_purpose"].get("agent_run", 0) >= 1


def test_ai_audit_percentile_helper_handles_edge_cases():
    from app.services.ai_audit import _percentile

    assert _percentile([], 95) == 0
    assert _percentile([10], 95) == 10
    values = [5, 1, 3, 2, 4]
    assert _percentile(values, 50) == 3
    assert _percentile(values, 95) == 5
    assert now_utc() is not None
