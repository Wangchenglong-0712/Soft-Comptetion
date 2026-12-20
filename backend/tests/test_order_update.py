"""一句话改委托 API 测试：原地改单（预算/日期/偏好）、回执、错误状态。"""

FLIGHT_TEXT = "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效"


def _create_watching(client, text: str = FLIGHT_TEXT) -> dict:
    spec = client.post("/api/orders/parse", json={"text": text}).json()["spec"]
    spec["user_id"] = "u_demo"
    order = client.post("/api/orders", json=spec).json()["order"]
    return client.post(f"/api/orders/{order['id']}/activate").json()["order"]


def test_update_budget_in_place(client):
    order = _create_watching(client)
    assert order["budget_max"] == 800
    assert order["conditions"]["route"] == "福州-成都"

    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "预算改成700"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["changes"] == {"budget_max": [800, 700]}
    assert body["order"]["budget_max"] == 700
    assert body["order"]["id"] == order["id"]  # 原地改单，不是重建
    assert body["order"]["status"] == "watching"

    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    edited = [r for r in receipts if r["action"] == "updated"]
    assert edited and edited[-1]["detail"]["source"] == "user_edit"
    assert edited[-1]["detail"]["changes"] == {"budget_max": [800, 700]}
    assert edited[-1]["detail"]["input"] == "预算改成700"


def test_update_date_and_prefs(client):
    order = _create_watching(client)

    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "改到后天出发"})
    assert resp.status_code == 200
    new_date = resp.json()["changes"]["date"][1]
    assert resp.json()["order"]["conditions"]["date"] == new_date

    resp2 = client.post(f"/api/orders/{order['id']}/update", json={"text": "只要直飞，改成三张"})
    assert resp2.status_code == 200
    changes = resp2.json()["changes"]
    assert changes["direct_only"] == [None, "true"]
    assert changes["quantity"] == [2, 3]


def test_update_nonsense_returns_422(client):
    order = _create_watching(client)
    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "嗯……就那样吧"})
    assert resp.status_code == 422
    assert "换个说法" in resp.json()["detail"]


def test_update_finished_or_missing_order(client):
    order = _create_watching(client)
    client.post(f"/api/orders/{order['id']}/cancel")
    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "预算改成700"})
    assert resp.status_code == 409

    assert client.post("/api/orders/999/update", json={"text": "预算改成700"}).status_code == 404
