"""演示沙箱与数据生命周期测试：演示/真实隔离、数据删除覆盖设备令牌/迁移码/outbox。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.models import (
    DelegationOrder,
    NotificationDelivery,
    User,
    UserDeviceToken,
    UserTransferCode,
)
from app.services.clock import now_utc


def _register(client) -> tuple[dict, dict]:
    reg = client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    return reg, headers


def _create_activate(client, headers: dict, user_id: str, route: str = "福州-成都") -> dict:
    payload = {
        "target": route,
        "category": "flight",
        "conditions": {"route": route, "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 1000,
        "alternatives": [],
        "raw_text": "",
        "parse_mode": "rules",
        "user_id": user_id,
        "valid_until": (now_utc() + timedelta(days=5)).isoformat() + "Z",
    }
    created = client.post("/api/orders", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    order = created.json()["order"]
    activated = client.post(f"/api/orders/{order['id']}/activate", headers=headers)
    assert activated.status_code == 200, activated.text
    return activated.json()["order"]


def test_demo_sandbox_uses_mock_while_real_order_stays_live_and_survives_reset(
    user_client, runtime
):
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    real_reg, real_headers = _register(user_client)
    real_order = _create_activate(user_client, real_headers, real_reg["user_id"])
    assert real_order["conditions"]["live_only"] == "true"

    session = user_client.post("/api/sandbox/session").json()
    assert session["demo"] is True
    assert session["user_id"].startswith("demo_")
    assert len(session["orders"]) == 3
    sandbox_headers = {
        "X-User-Id": session["user_id"],
        "X-User-Secret": session["user_secret"],
    }
    sandbox_orders = user_client.get(
        f"/api/orders?user_id={session['user_id']}", headers=sandbox_headers
    ).json()["orders"]
    assert len(sandbox_orders) == 3
    assert all("live_only" not in (o["conditions"] or {}) for o in sandbox_orders)

    # Mock 注入只命中演示沙箱，不会污染真实 live_only 委托
    assert user_client.post("/api/demo/inject/flight_price_drop", headers=admin).status_code == 200
    sandbox_cards = user_client.get(
        f"/api/cards?user_id={session['user_id']}", headers=sandbox_headers
    ).json()["cards"]
    assert len(sandbox_cards) == 1
    real_cards = user_client.get(
        f"/api/cards?user_id={real_reg['user_id']}", headers=real_headers
    ).json()["cards"]
    assert real_cards == []

    # 演示重置：只清演示身份，真实用户身份/委托/回执审计链完整保留
    reset = user_client.post("/api/demo/reset", headers=admin)
    assert reset.status_code == 200
    assert reset.json()["deleted"]["orders"] == 3
    assert (
        user_client.get(
            f"/api/orders?user_id={session['user_id']}", headers=sandbox_headers
        ).status_code
        == 401
    )
    still = user_client.get(f"/api/orders/{real_order['id']}", headers=real_headers)
    assert still.status_code == 200
    assert still.json()["order"]["user_id"] == real_reg["user_id"]
    verify = user_client.get(
        f"/api/orders/{real_order['id']}/receipts/verify", headers=real_headers
    )
    assert verify.status_code == 200
    assert verify.json()["valid"] is True


def test_sandbox_reset_keeps_credentials_and_reseeds_orders(user_client, runtime):
    session = user_client.post("/api/sandbox/session").json()
    headers = {
        "X-User-Id": session["user_id"],
        "X-User-Secret": session["user_secret"],
    }
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    user_client.post("/api/demo/inject/flight_price_drop", headers=admin)
    cards = user_client.get(
        f"/api/cards?user_id={session['user_id']}", headers=headers
    ).json()["cards"]
    assert len(cards) == 1

    reset = user_client.post("/api/sandbox/reset", headers=headers)
    assert reset.status_code == 200, reset.text
    assert len(reset.json()["order_ids"]) == 3
    orders = user_client.get(
        f"/api/orders?user_id={session['user_id']}", headers=headers
    ).json()["orders"]
    assert len(orders) == 3
    assert all(o["status"] == "watching" for o in orders)
    assert (
        user_client.get(
            f"/api/cards?user_id={session['user_id']}", headers=headers
        ).json()["cards"]
        == []
    )
    assert user_client.post("/api/sandbox/reset").status_code == 403


def test_delete_user_cleans_device_tokens_transfer_codes_and_outbox(user_client, runtime):
    reg, headers = _register(user_client)
    uid = reg["user_id"]
    code = user_client.post("/api/users/transfer/code", headers=headers).json()["transfer_code"][
        "code"
    ]
    claimed = user_client.post(
        "/api/users/transfer/claim", json={"code": code, "label": "second-device"}
    )
    assert claimed.status_code == 200

    runtime.outbox.enqueue(
        channel="webhook",
        target="https://example.invalid/hook",
        payload={"text": "user payload"},
        user_id=uid,
    )
    with runtime.session_factory() as session:
        assert session.scalars(select(UserDeviceToken).where(UserDeviceToken.user_id == uid)).all()
        assert session.get(UserTransferCode, code) is not None
        delivery = session.scalars(
            select(NotificationDelivery).where(NotificationDelivery.user_id == uid)
        ).one()
        assert delivery.payload["text"] == "user payload"

    deleted = user_client.request(
        "DELETE", "/api/me/data", headers=headers, json={"confirm": True}
    )
    assert deleted.status_code == 200, deleted.text
    counts = deleted.json()["deleted"]
    assert counts["device_tokens"] == 1
    assert counts["transfer_codes"] == 1
    assert counts["outbox_deliveries"] == 1

    with runtime.session_factory() as session:
        assert session.get(User, uid) is None
        assert session.scalars(select(UserDeviceToken).where(UserDeviceToken.user_id == uid)).all() == []
        assert session.scalars(select(UserTransferCode).where(UserTransferCode.user_id == uid)).all() == []
        assert session.scalars(select(NotificationDelivery).where(NotificationDelivery.user_id == uid)).all() == []
        assert session.scalars(select(DelegationOrder).where(DelegationOrder.user_id == uid)).all() == []


def test_demo_seed_specs_do_not_conflict_on_any_weekday(monkeypatch):
    """演示种子三张委托在任意星期都不应触发一人一单/日期重叠判重（周末回归）。"""
    from datetime import date

    from app.engines.order_parser import ParsedOrderSpec
    from app.services import demo_sandbox
    from app.services.order_service import OrderService
    from app.services.text import normalized_match

    base_monday = date(2026, 12, 21)
    for offset in range(7):
        day = base_monday + timedelta(days=offset)
        monkeypatch.setattr(
            demo_sandbox,
            "shanghai_now",
            lambda day=day: datetime(day.year, day.month, day.day, 9, 0),
        )
        specs = [
            ParsedOrderSpec(**fields, parse_mode="rules") for fields in demo_sandbox.seed_specs()
        ]
        assert len(specs) == 3
        for i in range(len(specs)):
            for j in range(i + 1, len(specs)):
                a, b = specs[i], specs[j]
                duplicate = normalized_match(a.target, b.target) and OrderService._date_sig_overlaps(
                    OrderService._date_sig(a.conditions), OrderService._date_sig(b.conditions)
                )
                assert not duplicate, f"{day}: {a.target} / {b.target} 日期重叠"
