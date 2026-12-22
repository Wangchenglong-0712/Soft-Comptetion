"""AI+ 新数据的用户数据主权测试：导出包含新数据，删除彻底清理新表。"""

from __future__ import annotations

from sqlalchemy import func, select

from app.models import (
    AgentRun,
    AgentSession,
    AIInvocation,
    ChannelBindCode,
    ChannelBinding,
    OrderMember,
    OrderMemberVote,
    OrderShare,
    TripPlan,
    UserPreference,
)


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def test_ai_data_export_and_delete_cleanup(user_client, runtime):
    reg, headers = _register(user_client)
    uid = reg["user_id"]
    for text in (
        "帮我蹲2月14日福州到成都的晚班直飞机票，预算800，两张",
        "帮我蹲2月16日福州到成都的晚班直飞机票，预算850，两张",
    ):
        spec = user_client.post("/api/orders/parse", json={"text": text}, headers=headers).json()["spec"]
        spec["user_id"] = uid
        spec["conditions"]["live_only"] = "true"
        order = user_client.post("/api/orders", json=spec, headers=headers).json()["order"]
        user_client.post(f"/api/orders/{order['id']}/activate", headers=headers)
    order_id = order["id"]

    # 产生各类 AI 数据：偏好记忆、AI 草稿审计、时机预测审计、行程规划、绑定码
    assert user_client.get("/api/me/preferences", headers=headers).json()["preferences"]["entries"]
    user_client.post("/api/ai/draft", json={"text": "明天福州飞成都 预算800 两张"}, headers=headers)
    user_client.post("/api/agent/run", json={"text": "我的委托"}, headers=headers)
    user_client.get(f"/api/orders/{order_id}/forecast", headers=headers)
    user_client.post(f"/api/orders/{order_id}/trip-plan", json={"notes": "住春熙路"}, headers=headers)
    code = user_client.post("/api/me/channel-bindings/feishu/code", headers=headers).json()["binding_code"]["code"]
    # 绑定到飞书（产生 ChannelBinding）
    user_client.post(
        "/api/bots/feishu/events",
        json={
            "header": {"event_type": "im.message.receive_v1"},
            "event": {
                "sender": {"sender_id": {"open_id": "ou_export_test"}},
                "message": {"message_id": "om_1", "message_type": "text", "content": '{"text":"绑定 ' + code + '"}'},
            },
        },
    )

    exported = user_client.get("/api/me/export", headers=headers)
    assert exported.status_code == 200, exported.text
    data = exported.json()["data"]
    assert data["preferences"]["entries"]
    assert len(data["trip_plans"]) == 1
    assert len(data["channel_bindings"]) == 1
    assert any(item["purpose"] == "ai_draft" for item in data["ai_invocations"])
    assert any(item["purpose"] == "price_forecast" for item in data["ai_invocations"])
    assert any(item["purpose"] == "agent_run" for item in data["ai_invocations"])
    assert len(data["agent_sessions"]) == 1
    assert len(data["agent_runs"]) >= 1
    assert exported.json()["verification"]["valid"] is True

    # 删除全部数据：新表数据一并清理，只留匿名清理审计
    deleted = user_client.request("DELETE", "/api/me/data", headers=headers, json={"confirm": True})
    assert deleted.status_code == 200, deleted.text
    counts = deleted.json()["deleted"]
    assert counts["preferences"] == 1
    assert counts["trip_plans"] >= 1
    assert counts["channel_bindings"] == 1
    assert counts["ai_invocations"] >= 2
    assert counts["agent_sessions"] == 1
    assert counts["agent_runs"] >= 1

    with runtime.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(UserPreference).where(UserPreference.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(TripPlan).where(TripPlan.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(ChannelBinding).where(ChannelBinding.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(ChannelBindCode).where(ChannelBindCode.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(AIInvocation).where(AIInvocation.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(AgentSession).where(AgentSession.user_id == uid)) == 0
        assert session.scalar(select(func.count()).select_from(AgentRun).where(AgentRun.user_id == uid)) == 0


def test_owner_delete_cleans_shared_order_memberships(user_client, runtime):
    owner, owner_h = _register(user_client)
    member, member_h = _register(user_client)
    spec = user_client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲2月14日福州到成都的晚班机票，预算800，两张"},
        headers=owner_h,
    ).json()["spec"]
    spec["user_id"] = owner["user_id"]
    spec["conditions"]["live_only"] = "true"
    order = user_client.post("/api/orders", json=spec, headers=owner_h).json()["order"]
    user_client.post(f"/api/orders/{order['id']}/activate", headers=owner_h)
    share = user_client.post(f"/api/orders/{order['id']}/share", headers=owner_h).json()["share"]
    user_client.post(
        "/api/shares/join",
        json={"code": share["code"], "display_name": "搭子", "preferences": {"budget_max": 600}},
        headers=member_h,
    )
    # 成员删除自己的数据：只移除自己的成员关系，发起人共享仍保留
    res = user_client.request("DELETE", "/api/me/data", headers=member_h, json={"confirm": True})
    assert res.status_code == 200
    assert res.json()["deleted"]["shared_memberships"] == 1
    assert user_client.get(f"/api/orders/{order['id']}/share", headers=owner_h).status_code == 200

    # 发起人删除：共享、成员与订单全部清理
    res_owner = user_client.request("DELETE", "/api/me/data", headers=owner_h, json={"confirm": True})
    assert res_owner.status_code == 200
    with runtime.session_factory() as session:
        assert session.scalar(select(func.count()).select_from(OrderShare)) == 0
        assert session.scalar(select(func.count()).select_from(OrderMember)) == 0
        assert session.scalar(select(func.count()).select_from(OrderMemberVote)) == 0
