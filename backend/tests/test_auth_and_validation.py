"""用户身份、资源归属校验、输入边界与限流测试。"""

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import User
from app.services.clock import next_weekday

TICKET_SPEC = {
    "target": "梵高光影艺术展",
    "category": "ticket",
    # 与演示注入器的“下一个周六”动态日期保持一致，避免固定日期过期
    "conditions": {"date": next_weekday(5).isoformat()},
    "quantity": 2,
    "budget_max": 200,
}

FLIGHT_SPEC = {
    "target": "福州-成都",
    "category": "flight",
    "conditions": {"route": "福州-成都", "date": "2027-02-14"},
    "quantity": 1,
    "budget_max": 800,
}


def _register(anon) -> dict:
    resp = anon.post("/api/users/register")
    assert resp.status_code == 200
    return resp.json()


def _headers(reg: dict) -> dict:
    return {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def test_register_returns_unique_identity_and_stores_hash_only(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        a = _register(anon)
        b = _register(anon)
        assert a["user_id"].startswith("u_") and a["user_secret"]
        assert a["user_id"] != b["user_id"] and a["user_secret"] != b["user_secret"]
        with runtime.session_factory() as session:
            row = session.get(User, a["user_id"])
            assert row is not None
            assert row.secret_hash != a["user_secret"]
            assert len(row.secret_hash) == 64


def test_user_cannot_touch_other_users_order(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        a, b = _register(anon), _register(anon)
        ha, hb = _headers(a), _headers(b)
        payload = {**TICKET_SPEC, "user_id": a["user_id"]}
        order = anon.post("/api/orders", json=payload, headers=ha).json()["order"]
        oid = order["id"]
        assert anon.post(f"/api/orders/{oid}/activate", headers=ha).status_code == 200

        # 匿名：401，且不能创建委托
        assert anon.get(f"/api/orders/{oid}").status_code == 401
        assert anon.post(f"/api/orders/{oid}/cancel").status_code == 401
        assert anon.post("/api/orders", json=payload).status_code == 401

        # B 访问 A 的资源：按不存在处理（404），不能读/改/取消/看回执/导出日历/付款
        assert anon.get(f"/api/orders/{oid}", headers=hb).status_code == 404
        assert anon.post(f"/api/orders/{oid}/cancel", headers=hb).status_code == 404
        assert (
            anon.post(
                f"/api/orders/{oid}/update", json={"text": "预算改成100"}, headers=hb
            ).status_code
            == 404
        )
        assert anon.get(f"/api/orders/{oid}/receipts", headers=hb).status_code == 404
        assert anon.get(f"/api/orders/{oid}/calendar.ics", headers=hb).status_code == 404
        assert anon.post(f"/api/orders/{oid}/payment/confirm", headers=hb).status_code == 404
        assert anon.post(f"/api/orders/{oid}/payment/abandon", headers=hb).status_code == 404
        # B 也不能冒用 A 的 user_id 创建委托
        assert anon.post("/api/orders", json=payload, headers=hb).status_code == 403

        # A 自己的列表只返回自己的单
        orders_a = anon.get(f"/api/orders?user_id={a['user_id']}", headers=ha).json()["orders"]
        assert [o["id"] for o in orders_a] == [oid]
        # B 带自己的 user_id 查 A 的单 → 403；伪造查询串 → 401
        assert anon.get(f"/api/orders?user_id={a['user_id']}", headers=hb).status_code == 403
        bad = {"X-User-Id": a["user_id"], "X-User-Secret": "wrong-secret"}
        assert anon.get(f"/api/orders?user_id={a['user_id']}", headers=bad).status_code == 401
        # A 能读自己的单与回执
        assert anon.get(f"/api/orders/{oid}", headers=ha).status_code == 200
        assert anon.get(f"/api/orders/{oid}/receipts", headers=ha).status_code == 200


def test_user_cannot_confirm_or_reject_other_users_card(runtime):
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    with TestClient(create_app(runtime=runtime)) as anon:
        a, b = _register(anon), _register(anon)
        ha, hb = _headers(a), _headers(b)
        payload = {**TICKET_SPEC, "user_id": a["user_id"]}
        order = anon.post("/api/orders", json=payload, headers=ha).json()["order"]
        anon.post(f"/api/orders/{order['id']}/activate", headers=ha)
        anon.post("/api/demo/inject/refund_exhibition", headers=admin)

        cards_a = anon.get(f"/api/cards?user_id={a['user_id']}", headers=ha).json()["cards"]
        cards_b = anon.get(f"/api/cards?user_id={b['user_id']}", headers=hb).json()["cards"]
        assert len(cards_a) == 1 and cards_b == []
        card_id = cards_a[0]["id"]

        # 匿名 401；B 对 A 的卡片确认/拒绝 → 404；管理员可看全量
        assert anon.post(f"/api/cards/{card_id}/confirm").status_code == 401
        assert anon.post(f"/api/cards/{card_id}/confirm", headers=hb).status_code == 404
        assert anon.post(f"/api/cards/{card_id}/reject", headers=hb).status_code == 404
        assert len(anon.get("/api/cards", headers=admin).json()["cards"]) == 1

        # 卡片仍为待确认，A 可以正常确认
        confirmed = anon.post(f"/api/cards/{card_id}/confirm", headers=ha)
        assert confirmed.status_code == 200
        assert confirmed.json()["order"]["status"] == "executed"


def test_user_ws_receives_own_card_after_first_frame_auth(runtime):
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    with TestClient(create_app(runtime=runtime)) as anon:
        a, b = _register(anon), _register(anon)
        ha = _headers(a)

        payload = {**TICKET_SPEC, "user_id": a["user_id"]}
        order = anon.post("/api/orders", json=payload, headers=ha).json()["order"]
        anon.post(f"/api/orders/{order['id']}/activate", headers=ha)

        with anon.websocket_connect("/ws") as ws:
            ws.send_json(
                {"type": "auth", "user_id": a["user_id"], "user_secret": a["user_secret"]}
            )
            assert ws.receive_json()["role"] == "user"

            anon.post("/api/demo/inject/refund_exhibition", headers=admin)
            msg = ws.receive_json()
            assert msg["type"] == "card"
            assert msg["card"]["order_id"] == order["id"]
        assert b["user_id"] != a["user_id"]


def test_parse_text_limits(client):
    assert client.post("/api/orders/parse", json={"text": ""}).status_code == 422
    assert client.post("/api/orders/parse", json={"text": "蹲" * 501}).status_code == 422
    assert client.post("/api/orders/parse", json={"text": "帮我蹲一张票"}).status_code == 200


def test_create_order_field_bounds(client):
    base = {**FLIGHT_SPEC, "user_id": "u_demo"}
    bad_cases = [
        {"quantity": 0},
        {"quantity": -1},
        {"budget_max": 0},
        {"budget_max": -10},
        {"target": "   "},
        {"conditions": {"route": "x" * 201}},
        {"valid_until": "2020-01-01T00:00:00"},
        {"raw_text": "x" * 501},
    ]
    for patch in bad_cases:
        resp = client.post("/api/orders", json={**base, **patch})
        assert resp.status_code == 422, f"should reject {patch}"

    # 带时区的有效期：归一化为 naive UTC 后正常创建（Asia/Shanghai 2030-01-01 00:00 = 2029-12-31 16:00 UTC）
    ok = client.post("/api/orders", json={**base, "valid_until": "2030-01-01T00:00:00+08:00"})
    assert ok.status_code == 200
    assert ok.json()["order"]["valid_until_utc"] == "2029-12-31T16:00:00"


def test_register_rate_limited(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        codes = [anon.post("/api/users/register").status_code for _ in range(11)]
        assert codes[:10] == [200] * 10
        assert codes[10] == 429


def test_parse_rate_limited(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        reg = anon.post("/api/users/register").json()
        headers = {
            "X-User-Id": reg["user_id"],
            "X-User-Secret": reg["user_secret"],
        }
        text = "帮我蹲周六的梵高光影艺术展退票，预算200，两张"
        # 匿名解析已被禁止，必须携带用户凭证（防止绕过配额消耗云端额度）
        assert anon.post("/api/orders/parse", json={"text": text}).status_code == 401
        codes = [
            anon.post("/api/orders/parse", json={"text": text}, headers=headers).status_code
            for _ in range(31)
        ]
        assert codes[:30] == [200] * 30
        assert codes[30] == 429
