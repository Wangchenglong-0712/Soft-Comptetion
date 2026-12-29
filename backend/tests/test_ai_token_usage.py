"""AI token 用量与成本可观测性测试：审计落库、统计聚合、成本估算、token 配额与智能体多步累计（零网络）。"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import create_engine

from app.config import Settings
from app.db import init_db
from app.enums import OrderCategory, OrderStatus, ReceiptAction
from app.models import AIInvocation, DelegationOrder, Receipt
from app.services.agent_runtime import AgentEngine, AgentRunState, AgentTool
from app.services.ai_audit import AIAuditService
from app.services.ai_quota import AIQuotaExceeded, AIQuotaGuard
from app.services.llm_client import LLMError


def _register(client) -> tuple[dict, dict]:
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def test_ai_audit_records_tokens_and_estimates_cost(session_factory):
    settings = Settings(ai_price_prompt_per_mtok=2.0, ai_price_completion_per_mtok=8.0)
    audit = AIAuditService(session_factory, settings=settings)
    audit.record(
        purpose="agent_run",
        provider="deepseek",
        model="deepseek-chat",
        mode="cloud",
        status="ok",
        latency_ms=120,
        user_id="u1",
        usage={"prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500},
    )
    audit.record(
        purpose="ai_draft",
        provider="local",
        model="ww-local-intent-v1",
        mode="local",
        status="ok",
        latency_ms=10,
        user_id="u1",
    )
    audit.record(
        purpose="agent_run",
        provider="deepseek",
        model="deepseek-chat",
        mode="cloud",
        status="ok",
        latency_ms=80,
        user_id="u2",
        usage={"prompt_tokens": 200, "completion_tokens": 100, "total_tokens": 300},
    )
    stats = audit.stats()
    assert stats["tokens"] == {
        "prompt_tokens": 1200,
        "completion_tokens": 600,
        "total_tokens": 1800,
    }
    assert stats["cost"]["configured"] is True
    # (1200 * 2 + 600 * 8) / 1_000_000 = 0.0072
    assert stats["cost"]["estimated_usd"] == 0.0072
    purpose = stats["purpose_detail"]["agent_run"]
    assert purpose["tokens"] == {
        "prompt_tokens": 1200,
        "completion_tokens": 600,
        "total_tokens": 1800,
    }
    assert purpose["estimated_cost_usd"] == 0.0072
    day = stats["by_day"][-1]
    assert day["total_tokens"] == 1800
    # 按用户统计与当日 token 计数（只计云端/降级非本地 provider）
    mine = audit.stats(user_id="u1")
    assert mine["tokens"]["total_tokens"] == 1500
    assert audit.count_cloud_tokens_today("u1") == 1500
    assert audit.count_cloud_tokens_today("u2") == 300
    assert audit.count_cloud_tokens_today(None) == 0
    invocations = audit.list_invocations(user_id="u1")["invocations"]
    first = next(item for item in invocations if item["purpose"] == "agent_run")
    assert first["tokens"] == {
        "prompt_tokens": 1000,
        "completion_tokens": 500,
        "total_tokens": 1500,
    }

    # 未配置单价时只统计 token，不编造金额
    plain = AIAuditService(session_factory)
    plain_stats = plain.stats()
    assert plain_stats["cost"]["configured"] is False
    assert plain_stats["cost"]["estimated_usd"] is None


def test_ai_quota_guard_enforces_daily_token_limit(session_factory):
    settings = Settings(ai_daily_cloud_call_limit=100, ai_daily_cloud_token_limit=500)
    audit = AIAuditService(session_factory, settings=settings)
    guard = AIQuotaGuard(audit, settings)
    assert guard.has_capacity("u_tokens") is True
    audit.record(
        purpose="agent_run",
        provider="deepseek",
        model="deepseek-chat",
        mode="cloud",
        status="ok",
        user_id="u_tokens",
        usage={"prompt_tokens": 300, "completion_tokens": 200, "total_tokens": 500},
    )
    assert guard.has_capacity("u_tokens") is False
    try:
        guard.reserve("u_tokens")
    except AIQuotaExceeded as exc:
        assert exc.kind == "tokens"
        assert exc.limit == 500
        assert "token" in str(exc)
    else:  # pragma: no cover - 断言失败路径
        raise AssertionError("token 超限应拒绝预留")
    # 其他用户不受影响
    assert guard.reserve("u_other") is not None


def test_token_limit_returns_429_via_api_even_when_call_limit_unlimited(
    runtime, client, user_client, monkeypatch
):
    reg, headers = _register(user_client)
    monkeypatch.setattr(runtime.settings, "ai_daily_cloud_call_limit", 0)
    monkeypatch.setattr(runtime.settings, "ai_daily_cloud_token_limit", 120)
    runtime.ai_audit.record(
        purpose="agent_run",
        provider="deepseek",
        model="deepseek-chat",
        mode="cloud",
        status="ok",
        user_id=reg["user_id"],
        usage={"prompt_tokens": 70, "completion_tokens": 50, "total_tokens": 120},
    )
    res = user_client.post(
        "/api/ai/draft",
        json={"text": "帮我蹲明天福州飞成都的机票，预算800"},
        headers=headers,
    )
    assert res.status_code == 429
    assert "token 用量已达上限" in res.json()["detail"]
    ops = client.get("/api/ai/ops").json()
    assert ops["quota"]["daily_cloud_token_limit"] == 120
    assert "daily_cloud_call_limit" in ops["quota"]


def test_agent_cloud_loop_accumulates_usage_into_audit(user_client, runtime):
    class UsageLLM:
        model = "fake-usage-llm"

        def __init__(self):
            self.calls = 0

        def chat_with_tools(self, messages, tools=None, temperature=0.1):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "",
                    "tool_calls": [{"id": "c1", "name": "list_orders", "arguments": {}}],
                    "finish_reason": "tool_calls",
                    "usage": {"prompt_tokens": 40, "completion_tokens": 10, "total_tokens": 50},
                }
            return {
                "content": "已查询你的委托。",
                "tool_calls": [],
                "finish_reason": "stop",
                "usage": {"prompt_tokens": 60, "completion_tokens": 15, "total_tokens": 75},
            }

    reg, headers = _register(user_client)
    runtime.agent._llm = UsageLLM()  # noqa: SLF001
    res = user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers)
    assert res.status_code == 200, res.text
    assert res.json()["mode"] == "cloud"
    invocations = user_client.get(
        "/api/ai/invocations", headers={"X-Admin-Token": runtime.settings.admin_token}
    ).json()["invocations"]
    run = next(item for item in invocations if item["purpose"] == "agent_run")
    assert run["tokens"] == {
        "prompt_tokens": 100,
        "completion_tokens": 25,
        "total_tokens": 125,
    }
    assert runtime.ai_audit.count_cloud_tokens_today(reg["user_id"]) == 125


def test_agent_engine_run_cloud_sums_usage_across_steps():
    responses = [
        {
            "content": "",
            "tool_calls": [{"id": "c1", "name": "ping", "arguments": {}}],
            "finish_reason": "tool_calls",
            "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12},
        },
        {
            "content": "完成",
            "tool_calls": [],
            "finish_reason": "stop",
            "usage": {"prompt_tokens": 20, "completion_tokens": 5, "total_tokens": 25},
        },
    ]

    class EngineLLM:
        def chat_with_tools(self, messages, tools=None, **kwargs):
            return responses.pop(0)

    tool = AgentTool(
        name="ping",
        description="ping",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: {"ok": True},
    )
    state = AgentRunState()
    result = AgentEngine().run_cloud(
        llm=EngineLLM(),
        system_prompt="sys",
        history=[],
        user_text="hi",
        tools={"ping": tool},
        state=state,
    )
    assert result["reply"] == "完成"
    assert state.usage == {"prompt_tokens": 30, "completion_tokens": 7, "total_tokens": 37}


def test_pilot_metrics_includes_tokens_and_paid_totals(tmp_path, monkeypatch):
    from scripts.pilot_metrics import collect_metrics

    db_path = tmp_path / "pilot.db"
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        init_db(engine)
        from sqlalchemy.orm import sessionmaker

        factory = sessionmaker(bind=engine, expire_on_commit=False)
        now = datetime(2026, 12, 20, 2, 0, 0)
        with factory.begin() as session:
            order = DelegationOrder(
                user_id="u_pilot",
                target="福州-成都机票",
                category=OrderCategory.FLIGHT,
                conditions={"route": "福州-成都", "date": "2027-02-14"},
                quantity=2,
                valid_until=now,
                status=OrderStatus.EXECUTED,
                created_at=now,
                updated_at=now,
            )
            session.add(order)
            session.flush()
            session.add(
                AIInvocation(
                    user_id="u_pilot",
                    purpose="agent_run",
                    provider="deepseek",
                    model="deepseek-chat",
                    mode="cloud",
                    prompt_tokens=100,
                    completion_tokens=50,
                    total_tokens=150,
                )
            )
            session.add(
                Receipt(
                    order_id=order.id,
                    action=ReceiptAction.PAYMENT_CONFIRMED,
                    detail={"quantity": 2, "total_price": 1600, "paid_amount": 1560},
                )
            )
            session.add(
                Receipt(
                    order_id=order.id,
                    action=ReceiptAction.PAYMENT_CONFIRMED,
                    detail={"quantity": 1, "total_price": 700, "paid_amount": None},
                )
            )
    finally:
        engine.dispose()
    monkeypatch.setenv("AI_PRICE_PROMPT_PER_MTOK", "2")
    monkeypatch.setenv("AI_PRICE_COMPLETION_PER_MTOK", "8")
    metrics = collect_metrics(db_path)
    assert metrics["ai"]["tokens"] == {
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
    }
    assert metrics["ai"]["cost_pricing_configured"] is True
    assert metrics["ai"]["estimated_cost_usd"] == round((100 * 2 + 50 * 8) / 1_000_000, 6)
    assert metrics["real_price_history"]["paid_total"] == 2260
    assert metrics["real_price_history"]["paid_quantity"] == 3
    dominance = metrics["ai_dominance"]
    assert dominance["format"] == "wingwatch-ai-dominance-v1"
    assert dominance["components"]["assist_autonomy_share"] == 1.0
    assert dominance["inputs"]["orders_total"] == 1
    assert 0.0 <= dominance["composite_rate"] <= 1.0


def test_agent_engine_cloud_failure_keeps_usage_collected_so_far():
    class FailingLLM:
        def __init__(self):
            self.calls = 0

        def chat_with_tools(self, messages, tools=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                return {
                    "content": "",
                    "tool_calls": [{"id": "c1", "name": "ping", "arguments": {}}],
                    "finish_reason": "tool_calls",
                    "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6},
                }
            raise LLMError("upstream 503")

    tool = AgentTool(
        name="ping",
        description="ping",
        parameters={"type": "object", "properties": {}},
        handler=lambda args: {"ok": True},
    )
    state = AgentRunState()
    try:
        AgentEngine().run_cloud(
            llm=FailingLLM(),
            system_prompt="sys",
            history=[],
            user_text="hi",
            tools={"ping": tool},
            state=state,
        )
    except LLMError:
        pass
    assert state.usage == {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}
