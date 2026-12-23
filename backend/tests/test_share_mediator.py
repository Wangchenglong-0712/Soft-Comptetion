"""AI 搭子协调员测试：本地协调模板 / 云端事实护栏降级 / 权限 / 智能体工具 / 审计。"""

from __future__ import annotations

from app.services.llm_client import LLMError

from test_shared_delegation import _create_watching_order, _register


class FakeLLM:
    model = "mock-mediator-llm"

    def __init__(self, payload=None, error=None):
        self.payload = payload
        self.error = error
        self.calls = 0

    def chat_json(self, system_prompt, user_prompt, **kwargs):
        self.calls += 1
        if self.error:
            raise LLMError(self.error) if isinstance(self.error, str) else self.error
        return self.payload


def _setup_share(user_client):
    owner, owner_h = _register(user_client)
    m1, m1_h = _register(user_client)
    m2, m2_h = _register(user_client)
    order = _create_watching_order(user_client, owner_h)
    share = user_client.post(f"/api/orders/{order['id']}/share", headers=owner_h).json()["share"]
    code = share["code"]
    user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小王", "preferences": {"budget_max": 650, "time_pref": "早", "direct_only": True}},
        headers=m1_h,
    )
    user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小李", "preferences": {"budget_max": 720, "time_pref": "晚", "airline": "川航"}},
        headers=m2_h,
    )
    return owner, owner_h, m1_h, order, code


def test_share_mediator_local_template_conflicts_and_impacts(user_client, runtime):
    owner, owner_h, m1_h, order, code = _setup_share(user_client)
    res = user_client.post(f"/api/shares/{code}/mediate", headers=owner_h)
    assert res.status_code == 200, res.text
    med = res.json()["mediation"]
    assert med["code"] == code
    assert med["order_id"] == order["id"]
    assert med["source"] == "local_model"
    assert med["mode"] == "local"
    assert med["stance"] == "coordination_needed"
    assert med["member_count"] == 3
    assert med["conflicts"]
    assert any("预算" in c for c in med["conflicts"])
    impacts = {item["display_name"]: item for item in med["member_impacts"]}
    assert "小王" in impacts
    owner_impact = next(
        item for item in med["member_impacts"] if item["role"] == "owner"
    )
    # 发起人预算 800 > 最严格共识 650 → 需要让步
    assert owner_impact["asked_to_concede"] is True
    assert "让步" in owner_impact["impact"]
    assert any("预算冲突" in s for s in med["suggestions"])
    assert any("时段冲突" in s for s in med["suggestions"])
    assert med["consensus"]["budget_max"] == 650
    assert med["disclaimer"]
    # 成员也可以发起协调（使用共享码）；非成员 403
    member_res = user_client.post(f"/api/shares/{code}/mediate", headers=m1_h)
    assert member_res.status_code == 200, member_res.text
    outsider, outsider_h = _register(user_client)
    assert user_client.post(f"/api/shares/{code}/mediate", headers=outsider_h).status_code == 403
    # 发起人也可走订单路径；非发起人 404
    owner_path = user_client.post(f"/api/orders/{order['id']}/share/mediate", headers=owner_h)
    assert owner_path.status_code == 200, owner_path.text
    assert user_client.post(f"/api/orders/{order['id']}/share/mediate", headers=m1_h).status_code == 404
    # AI 审计
    invocations = runtime.ai_audit.list_invocations(user_id=owner["user_id"])["invocations"]
    assert any(i["purpose"] == "share_mediate" and i["order_id"] == order["id"] for i in invocations)


def test_share_mediator_cloud_grounding_and_fallback(user_client, runtime):
    owner, owner_h, _m1_h, order, code = _setup_share(user_client)
    runtime.share_mediator._llm = FakeLLM(
        {
            "headline": "3 人里有预算与时段冲突，建议先统一预算",
            "summary": "最严格预算为 ¥650，时段需要投票决定，当前共有 3 位成员。",
            "member_impacts": [{"display_name": "我（发起人）", "impact": "预算 ¥800 高于共识 ¥650，需要让步到 ¥650"}],
            "suggestions": ["建议按 ¥650 预算执行，时段由投票决定"],
            "talking_points": ["先确认最在意预算还是时段"],
        }
    )
    ok = user_client.post(f"/api/shares/{code}/mediate", headers=owner_h)
    assert ok.status_code == 200, ok.text
    med = ok.json()["mediation"]
    assert med["source"] == "cloud_llm"
    assert med["provider"] == "deepseek"
    assert "650" in med["summary"]
    assert med["suggestions"][0].startswith("建议按 ¥650")
    impact = next(i for i in med["member_impacts"] if i["role"] == "owner")
    assert "¥800" in impact["impact"] and "¥650" in impact["impact"]

    runtime.share_mediator._llm = FakeLLM(
        {
            "headline": "已经帮大家以 ¥9999 改单",
            "summary": "只需 ¥8888",
            "member_impacts": [],
            "suggestions": ["立刻改单"],
            "talking_points": [],
        }
    )
    bad = user_client.post(f"/api/shares/{code}/mediate", headers=owner_h)
    assert bad.status_code == 200, bad.text
    med_bad = bad.json()["mediation"]
    assert med_bad["source"] == "local_model"
    assert med_bad["mode"] == "fallback"
    assert "事实之外的数字" in med_bad["fallback_reason"]
    assert "9999" not in med_bad["headline"]

    runtime.ai_policy.set(owner["user_id"], cloud_ai_enabled=False)
    fake = FakeLLM({"headline": "x", "summary": "y", "suggestions": [], "talking_points": []})
    runtime.share_mediator._llm = fake
    local = user_client.post(f"/api/shares/{code}/mediate", headers=owner_h).json()["mediation"]
    assert fake.calls == 0
    assert local["mode"] == "local"
    assert "仅本地 AI" in local["fallback_reason"]


def test_agent_mediate_share_tool_and_local_planner(user_client, runtime, client):
    owner, owner_h, _m1_h, order, _code = _setup_share(user_client)
    res = user_client.post(
        "/api/agent/run",
        json={"text": f"帮我和搭子协调一下 #{order['id']} 的冲突"},
        headers=owner_h,
    )
    assert res.status_code == 200, res.text
    body = res.json()
    steps = [step.get("name") for step in (body.get("steps") or []) if step.get("type") == "tool"]
    assert "mediate_share_consensus" in steps
    assert "协调" in body["reply"]
    assert body["mode"] == "local"
    caps = client.get("/api/agent/capabilities").json()
    names = {tool["name"] for tool in caps["tools"]}
    assert "mediate_share_consensus" in names
    status = user_client.get("/api/ai/status").json()
    assert "share_ai_mediator" in status["features"]
    assert status["share_mediator"]["enabled"] is True
