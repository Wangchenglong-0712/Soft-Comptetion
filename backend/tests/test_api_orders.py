"""委托单 API 测试：解析 / 创建 / 一人一单 / 生效 / 终止 / 回执。"""

import pytest


def _spec_payload(client, text: str) -> dict:
    resp = client.post("/api/orders/parse", json={"text": text})
    assert resp.status_code == 200
    spec = resp.json()["spec"]
    spec["user_id"] = "u_demo"
    return spec


def test_parse_returns_rules_spec_without_llm(client):
    spec = client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效"},
    ).json()["spec"]

    assert spec["parse_mode"] == "rules"  # 测试运行时无 LLM
    assert spec["target"] == "梵高光影艺术展"
    assert spec["quantity"] == 2
    assert spec["budget_max"] == 200
    assert spec["category"] == "ticket"
    assert spec["follow_up_questions"] == []


def test_parse_missing_budget_returns_follow_up(client):
    spec = client.post(
        "/api/orders/parse", json={"text": "帮我蹲周六的梵高光影艺术展退票，两张"}
    ).json()["spec"]
    assert any("预算" in q for q in spec["follow_up_questions"])


def test_create_activate_list_cancel_flow(client):
    spec = _spec_payload(client, "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    created = client.post("/api/orders", json=spec)
    assert created.status_code == 200
    order = created.json()["order"]
    assert order["status"] == "draft"
    assert order["valid_until_local"]  # 后端已换算本地时间

    # 生效
    activated = client.post(f"/api/orders/{order['id']}/activate").json()["order"]
    assert activated["status"] == "watching"

    # 列表
    orders = client.get("/api/orders").json()["orders"]
    assert orders[0]["id"] == order["id"]
    assert orders[0]["status"] == "watching"

    # 回执时间线
    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    assert [r["action"] for r in receipts] == ["created", "activated"]

    # 终止
    cancelled = client.post(f"/api/orders/{order['id']}/cancel").json()["order"]
    assert cancelled["status"] == "cancelled"


def test_duplicate_active_order_returns_409(client):
    spec = _spec_payload(client, "帮我蹲周六的梵高光影艺术展退票，预算200，两张，出现先问我，周五前有效")

    first = client.post("/api/orders", json=spec)
    assert first.status_code == 200

    second = client.post("/api/orders", json=spec)
    assert second.status_code == 409
    assert "一人一单" in second.json()["detail"]

    # 不同用户不受限
    spec_bob = dict(spec)
    spec_bob["user_id"] = "u_bob"
    assert client.post("/api/orders", json=spec_bob).status_code == 200


def test_missing_order_returns_404(client):
    assert client.post("/api/orders/999/activate").status_code == 404
    assert client.get("/api/orders/999").status_code == 404
    assert client.get("/api/orders/999/receipts").status_code == 404
    assert client.post("/api/orders/999/cancel").status_code == 404


def test_unknown_inject_scenario_returns_404(client):
    assert client.post("/api/demo/inject/nonexistent").status_code == 404
