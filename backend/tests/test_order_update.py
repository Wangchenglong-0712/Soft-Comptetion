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


def _create_window_watching(client) -> dict:
    text = "帮我盯下周福州到成都的机票，预算800，一张"
    spec = client.post("/api/orders/parse", json={"text": text}).json()["spec"]
    assert "date_start" in spec["conditions"] and "date_end" in spec["conditions"]
    spec["user_id"] = "u_demo"
    order = client.post("/api/orders", json=spec).json()["order"]
    return client.post(f"/api/orders/{order['id']}/activate").json()["order"]


def test_update_window_to_single_day_clears_window_keys(client):
    """日期窗口 → 单日：必须清掉 date_start/date_end，只保留 date。"""
    order = _create_window_watching(client)

    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "改到后天出发"})
    assert resp.status_code == 200
    body = resp.json()
    cond = body["order"]["conditions"]
    assert cond["date"] and "date_start" not in cond and "date_end" not in cond
    assert body["changes"]["date_start"][1] is None
    assert body["changes"]["date_end"][1] is None
    assert body["changes"]["date"][0] is None


def test_update_single_day_to_window_clears_date(client):
    """单日 → 日期窗口（规则解析）：清掉 date，只保留 date_start/date_end。"""
    order = _create_watching(client)

    resp = client.post(f"/api/orders/{order['id']}/update", json={"text": "改到 3 月 1 日到 5 日之间"})
    assert resp.status_code == 200
    cond = resp.json()["order"]["conditions"]
    assert cond["date_start"] == "2027-03-01" and cond["date_end"] == "2027-03-05"
    assert "date" not in cond


def test_update_to_window_with_llm_patch_missing_date_null_clears_date(client, runtime):
    """LLM 只给了 date_start/date_end、没显式给 date: null 时，服务层也自动清掉旧 date。"""
    order = _create_watching(client)
    old_date = order["conditions"]["date"]

    updated, changes = runtime.order_service.update_order(
        order["id"],
        {"date_start": "2027-03-01", "date_end": "2027-03-05"},
        text="改到3月1日到5日",
        parse_mode="llm",
    )
    assert "date" not in updated.conditions
    assert updated.conditions["date_start"] == "2027-03-01"
    assert updated.conditions["date_end"] == "2027-03-05"
    assert changes["date"] == [old_date, None]


def test_update_valid_until_must_be_future_and_tz_aware_is_normalized(client, runtime):
    from datetime import datetime

    from app.services.order_service import OrderEditError

    order = _create_watching(client)

    # 过去时间：拒绝
    try:
        runtime.order_service.update_order(
            order["id"], {"valid_until": "2020-01-01T00:00:00"}, text="改有效期", parse_mode="llm"
        )
        raise AssertionError("应当拒绝过去时间")
    except OrderEditError as exc:
        assert "晚于当前时间" in str(exc)

    # 带时区：归一化为 naive UTC，且不再与库内时间混算报错
    updated, _ = runtime.order_service.update_order(
        order["id"],
        {"valid_until": "2030-01-01T08:00:00+08:00"},
        text="改到2030年",
        parse_mode="llm",
    )
    assert updated.valid_until == datetime(2030, 1, 1, 0, 0, 0)
    assert updated.valid_until.tzinfo is None


def test_update_that_collides_with_another_active_order_is_rejected(client):
    """把日期改到与同用户另一张进行中委托单相同 → 409，且原条件回滚不变。"""
    spec1 = client.post("/api/orders/parse", json={"text": FLIGHT_TEXT}).json()["spec"]
    spec1["user_id"] = "u_demo"
    assert client.post("/api/orders", json=spec1).status_code == 200

    spec2 = client.post(
        "/api/orders/parse", json={"text": "帮我蹲2月15日福州到成都的机票，预算800，一张"}
    ).json()["spec"]
    spec2["user_id"] = "u_demo"
    order2 = client.post("/api/orders", json=spec2).json()["order"]
    assert order2["conditions"]["date"] == "2027-02-15"

    resp = client.post(f"/api/orders/{order2['id']}/update", json={"text": "改到2月14日出发"})
    assert resp.status_code == 409
    assert "一人一单" in resp.json()["detail"]

    fresh = client.get(f"/api/orders/{order2['id']}").json()["order"]
    assert fresh["conditions"]["date"] == "2027-02-15"
