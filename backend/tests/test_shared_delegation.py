"""P2-3 家庭/搭子共享委托测试：邀请码、偏好协调、共识应用、投票与权限。"""

from __future__ import annotations

from datetime import timedelta

from app.enums import CardStatus, EventChannel, EventSource, EventType
from app.models import DecisionCard, DelegationOrder, MonitorEvent, Receipt
from app.services.clock import now_utc


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _create_watching_order(client, headers, text="帮我蹲2月14日福州到成都的晚班机票，预算800，两张"):
    spec = client.post("/api/orders/parse", json={"text": text}, headers=headers).json()["spec"]
    spec["user_id"] = headers["X-User-Id"]
    spec["conditions"]["live_only"] = "true"
    order = client.post("/api/orders", json=spec, headers=headers).json()["order"]
    client.post(f"/api/orders/{order['id']}/activate", headers=headers)
    return order


def test_share_join_consensus_apply_and_votes(user_client, runtime):
    owner, owner_h = _register(user_client)
    m1, m1_h = _register(user_client)
    m2, m2_h = _register(user_client)
    order = _create_watching_order(user_client, owner_h)

    # 非发起人不能创建共享
    assert user_client.post(f"/api/orders/{order['id']}/share", headers=m1_h).status_code == 404
    share = user_client.post(f"/api/orders/{order['id']}/share", headers=owner_h).json()["share"]
    code = share["code"]
    assert len(code) == 8
    assert share["viewer_role"] == "owner"
    assert len(share["members"]) == 1
    assert share["members"][0]["role"] == "owner"

    # 成员加入：不同预算/时段，产生冲突与最严格共识
    joined1 = user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小王", "preferences": {"budget_max": 650, "time_pref": "早", "direct_only": True}},
        headers=m1_h,
    )
    assert joined1.status_code == 200, joined1.text
    joined2 = user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小李", "preferences": {"budget_max": 720, "time_pref": "晚", "airline": "川航"}},
        headers=m2_h,
    )
    assert joined2.status_code == 200, joined2.text
    assert joined2.json()["share"]["consensus"]["budget_max"] == 650
    assert joined2.json()["share"]["consensus"]["direct_only"] is True
    assert joined2.json()["share"]["consensus"]["time_pref"] is None
    assert any("时段偏好不一致" in c for c in joined2.json()["share"]["consensus"]["conflicts"])
    assert "小王" in joined2.json()["share"]["consensus"]["advice"]

    # 发起人自己加入被拒绝；非成员访问被拒绝
    assert user_client.post("/api/shares/join", json={"code": code, "display_name": "我"}, headers=owner_h).status_code == 409
    outsider, outsider_h = _register(user_client)
    assert user_client.get(f"/api/shares/{code}", headers=outsider_h).status_code == 403
    assert user_client.post(f"/api/shares/{code}/cards/1/vote", json={"vote": "agree"}, headers=outsider_h).status_code == 403

    # 只有发起人可应用共识；应用后委托预算与直飞条件更新并写回执
    assert user_client.post(f"/api/orders/{order['id']}/share/apply", headers=m1_h).status_code == 404
    applied = user_client.post(f"/api/orders/{order['id']}/share/apply", headers=owner_h)
    assert applied.status_code == 200, applied.text
    body = applied.json()
    assert body["changes"]["budget_max"] == [800, 650]
    assert body["changes"]["direct_only"] == [None, "true"]
    assert body["share"]["consensus"]["needs_update"] is False
    assert user_client.get(f"/api/orders/{order['id']}", headers=owner_h).json()["order"]["budget_max"] == 650
    with runtime.session_factory() as session:
        receipts = session.query(Receipt).filter(Receipt.order_id == order["id"]).all()
        assert any(r.detail.get("parse_mode") == "shared_consensus" for r in receipts)

    # 决策卡投票
    with runtime.session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-share-1",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"route": "福州-成都", "price": 600, "quantity": 2},
        )
        session.add(event)
        session.flush()
        card = DecisionCard(
            order_id=order["id"],
            event_id=event.id,
            title="福州-成都：降价出现！",
            price=600,
            quantity=2,
            deadline_at=now_utc() + timedelta(minutes=15),
            status=CardStatus.PENDING,
        )
        session.add(card)
        session.flush()
        card_id = card.id

    v1 = user_client.post(f"/api/shares/{code}/cards/{card_id}/vote", json={"vote": "agree"}, headers=m1_h)
    assert v1.status_code == 200, v1.text
    assert v1.json()["votes"]["agree"] == 1
    assert v1.json()["votes"]["viewer_vote"] == "agree"
    assert v1.json()["votes"]["all_agreed"] is False
    v2 = user_client.post(f"/api/shares/{code}/cards/{card_id}/vote", json={"vote": "agree"}, headers=m2_h)
    assert v2.json()["votes"]["agree"] == 2
    assert v2.json()["votes"]["all_agreed"] is False  # 发起人尚未投票
    v_owner = user_client.post(f"/api/shares/{code}/cards/{card_id}/vote", json={"vote": "agree"}, headers=owner_h)
    assert v_owner.json()["votes"]["all_agreed"] is True
    # 改票
    v2b = user_client.post(f"/api/shares/{code}/cards/{card_id}/vote", json={"vote": "wait"}, headers=m2_h)
    assert v2b.json()["votes"]["agree"] == 2 and v2b.json()["votes"]["wait"] == 1
    detail = user_client.get(f"/api/shares/{code}", headers=owner_h).json()["share"]
    assert detail["cards"][0]["votes"]["agree"] == 2

    # 成员可修改自己的偏好、退出；发起人可关闭共享
    patched = user_client.patch(
        f"/api/shares/{code}/me",
        json={"preferences": {"budget_max": 700, "time_pref": "晚"}, "display_name": "小李改"},
        headers=m2_h,
    )
    assert patched.status_code == 200
    assert patched.json()["share"]["consensus"]["budget_max"] == 650
    left = user_client.post(f"/api/shares/{code}/leave", headers=m2_h)
    assert left.status_code == 200
    assert all(m["display_name"] != "小李改" for m in left.json()["share"]["members"])
    owner_leave = user_client.post(f"/api/shares/{code}/leave", headers=owner_h)
    assert owner_leave.status_code == 409
    assert user_client.post(f"/api/orders/{order['id']}/share/apply", headers=owner_h).status_code == 409
    closed = user_client.delete(f"/api/orders/{order['id']}/share", headers=owner_h)
    assert closed.status_code == 200
    assert user_client.post("/api/shares/join", json={"code": code, "display_name": "新人"}, headers=m2_h).status_code == 404
    # 我的共享列表
    listing = user_client.get("/api/shares", headers=owner_h).json()["shares"]
    assert listing == []


def test_share_validation_and_listing(user_client):
    owner, owner_h = _register(user_client)
    order = _create_watching_order(user_client, owner_h)
    share = user_client.post(f"/api/orders/{order['id']}/share", headers=owner_h).json()["share"]
    code = share["code"]
    m1, m1_h = _register(user_client)
    bad = user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小王", "preferences": {"budget_max": -1}},
        headers=m1_h,
    )
    assert bad.status_code == 409
    bad_time = user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小王", "preferences": {"time_pref": "深夜"}},
        headers=m1_h,
    )
    assert bad_time.status_code == 409
    ok = user_client.post(
        "/api/shares/join",
        json={"code": code, "display_name": "小王", "preferences": {"budget_max": 700}},
        headers=m1_h,
    )
    assert ok.status_code == 200
    assert user_client.get("/api/shares", headers=m1_h).json()["shares"][0]["role"] == "member"
    assert user_client.get(f"/api/orders/{order['id']}/share", headers=m1_h).status_code == 200
    # 未开启共享的委托 404
    order2 = _create_watching_order(user_client, owner_h, "帮我蹲2月16日福州到成都的晚班机票，预算800，两张")
    assert user_client.get(f"/api/orders/{order2['id']}/share", headers=owner_h).status_code == 404
