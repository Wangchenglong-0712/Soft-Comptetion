"""P1-6 长期偏好记忆测试（学习 / 手工编辑 / 清空 / 草稿应用）。"""

from __future__ import annotations


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _create_flight_order(client, headers, text: str):
    spec = client.post("/api/orders/parse", json={"text": text}, headers=headers).json()["spec"]
    spec["user_id"] = headers["X-User-Id"]
    spec["conditions"]["live_only"] = "true"
    res = client.post("/api/orders", json=spec, headers=headers)
    assert res.status_code == 200, res.text
    return res.json()["order"]["id"]


def test_preference_learned_from_orders_and_applied_to_draft(user_client):
    _, headers = _register(user_client)
    _create_flight_order(user_client, headers, "帮我蹲2月14日福州到成都的晚班直飞机票，预算800，两张")
    _create_flight_order(user_client, headers, "帮我蹲2月16日福州到成都的晚班直飞机票，预算850，两张")

    profile = user_client.get("/api/me/preferences", headers=headers).json()["preferences"]
    entries = profile["entries"]
    assert entries["time_pref"]["value"] == "晚"
    assert entries["time_pref"]["source"] == "learned"
    assert entries["time_pref"]["evidence"] == 2
    assert entries["direct_only"]["value"] is True
    assert entries["quantity"]["value"] == 2
    assert entries["budget_max"]["value"] == 825  # 中位数
    assert entries["route"]["value"] == "福州-成都"
    assert profile["learning_enabled"] is True

    # AI 草稿：缺失字段由偏好记忆补全，且显式返回来源
    draft = user_client.post(
        "/api/ai/draft",
        json={"text": "帮我蹲明天福州飞成都的机票"},
        headers=headers,
    ).json()["draft"]
    applied_keys = {item["key"] for item in draft["preference_applied"]}
    assert {"time_pref", "direct_only", "quantity", "budget_max"} <= applied_keys
    assert draft["spec"]["budget_max"] == 825
    assert draft["spec"]["quantity"] == 2
    assert draft["spec"]["conditions"]["time_pref"] == "晚"
    assert draft["spec"]["conditions"]["direct_only"] == "true"


def test_preference_manual_edit_clear_and_refresh(user_client):
    _, headers = _register(user_client)
    _create_flight_order(user_client, headers, "帮我蹲2月14日福州到成都的晚班直飞机票，预算800，两张")
    _create_flight_order(user_client, headers, "帮我蹲2月16日福州到成都的晚班直飞机票，预算800，两张")

    updated = user_client.put(
        "/api/me/preferences",
        json={"entries": {"airline": "川航", "budget_max": 700}},
        headers=headers,
    )
    assert updated.status_code == 200, updated.text
    profile = updated.json()["preferences"]
    assert profile["entries"]["airline"]["value"] == "川航"
    assert profile["entries"]["airline"]["source"] == "manual"
    assert profile["entries"]["budget_max"]["value"] == 700
    assert profile["learning_enabled"] is False

    # 非法字段值被拒绝
    bad = user_client.put("/api/me/preferences", json={"entries": {"time_pref": "深夜"}}, headers=headers)
    assert bad.status_code == 422

    # 清空：条目清空且默认暂停学习，再 GET 不会被旧委托学回来
    cleared = user_client.delete("/api/me/preferences", headers=headers).json()["preferences"]
    assert cleared["entries"] == {}
    assert cleared["learning_enabled"] is False
    again = user_client.get("/api/me/preferences", headers=headers).json()["preferences"]
    assert again["entries"] == {}

    # 手动重新开启学习
    refreshed = user_client.post("/api/me/preferences/refresh", headers=headers).json()["preferences"]
    assert refreshed["learning_enabled"] is True
    assert "time_pref" in refreshed["entries"]

    # 删除偏好支持；未登录访问 401
    anon = user_client.get("/api/me/preferences")
    assert anon.status_code == 401


def test_preference_requires_evidence_and_is_per_user(user_client):
    _, headers_a = _register(user_client)
    _, headers_b = _register(user_client)
    _create_flight_order(user_client, headers_a, "帮我蹲2月14日福州到成都的晚班机票，预算800，两张")
    # 只有 1 条委托，不形成学习偏好
    profile = user_client.get("/api/me/preferences", headers=headers_a).json()["preferences"]
    assert profile["entries"] == {}
    profile_b = user_client.get("/api/me/preferences", headers=headers_b).json()["preferences"]
    assert profile_b["entries"] == {}
