"""系统日历只读订阅（token 哈希存储 / 轮换失效 / ICS 内容 / 数据主权）。"""

from __future__ import annotations

from sqlalchemy import select

from app.enums import OrderCategory, OrderStatus
from app.models import CalendarSubscription, DelegationOrder

from factories import make_order


def _add_order(session_factory, user_id, *, status=OrderStatus.WATCHING, category=OrderCategory.FLIGHT, target="福州-成都"):
    with session_factory.begin() as session:
        order = make_order(
            user_id=user_id,
            category=category,
            target=target,
            quantity=2,
            budget_max=800,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
        )
        order.status = status
        session.add(order)
        session.flush()
        return order.id


def test_calendar_subscription_token_storage_rotation_and_feed(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    uid, secret = reg["user_id"], reg["user_secret"]
    headers = {"X-User-Id": uid, "X-User-Secret": secret}
    watching_id = _add_order(runtime.session_factory, uid)
    _add_order(
        runtime.session_factory,
        uid,
        status=OrderStatus.EXECUTED,
        category=OrderCategory.TICKET,
        target="周六·梵高光影艺术展",
    )

    assert user_client.get("/api/me/calendar/subscription").status_code == 401
    assert user_client.post("/api/me/calendar/subscription").status_code == 401

    status = user_client.get("/api/me/calendar/subscription", headers=headers).json()
    assert status["subscription"]["active"] is False

    created = user_client.post(
        "/api/me/calendar/subscription", headers=headers, json={"label": "我的机票"}
    ).json()["subscription"]
    token = created["token"]
    path = created["path"]
    assert token and path.startswith("/api/calendar/") and path.endswith(".ics")
    assert created["label"] == "我的机票"
    assert created["active"] is True

    with runtime.session_factory() as session:
        row = session.scalars(select(CalendarSubscription)).one()
        assert row.token_hash != token
        assert token not in row.token_hash
        assert row.user_id == uid

    feed = user_client.get(path)
    assert feed.status_code == 200
    assert feed.headers["content-type"].startswith("text/calendar")
    text = feed.text
    assert "BEGIN:VCALENDAR" in text and "END:VCALENDAR" in text
    assert "X-WR-CALNAME:望航行程" in text
    assert "望航盯守中：福州-成都" in text
    assert f"UID:watch-{watching_id}@wingwatch" in text
    assert "周六·梵高光影艺术展（望航已订）" in text
    assert "望航已订" in text and "BEGIN:VEVENT" in text

    status = user_client.get("/api/me/calendar/subscription", headers=headers).json()
    assert status["subscription"]["active"] is True
    assert status["subscription"]["last_used_at"] is not None
    assert token not in str(status)

    # 轮换：旧链接立即失效，新链接可用
    rotated = user_client.post("/api/me/calendar/subscription", headers=headers).json()[
        "subscription"
    ]
    assert rotated["token"] != token and rotated["path"] != path
    assert user_client.get(path).status_code == 404
    assert user_client.get(rotated["path"]).status_code == 200
    assert user_client.get("/api/calendar/not-a-real-token-value.ics").status_code == 404

    # 撤销
    revoked = user_client.delete("/api/me/calendar/subscription", headers=headers).json()
    assert revoked["revoked"] is True
    assert user_client.get(rotated["path"]).status_code == 404
    assert (
        user_client.get("/api/me/calendar/subscription", headers=headers).json()[
            "subscription"
        ]["active"]
        is False
    )


def test_calendar_subscription_deleted_with_user_and_exported(runtime):
    uid, _secret = runtime.user_service.register()
    _add_order(runtime.session_factory, uid)
    created = runtime.calendar_subscriptions.create(uid)
    exported = runtime.audit_chain.export_user(uid)
    assert exported["data"]["calendar_subscription"]["label"] == "我的望航行程"
    assert created["token"] not in str(exported)

    deleted = runtime.audit_chain.delete_user_data(uid)
    assert deleted["deleted"]["calendar_subscription"] == 1
    assert runtime.calendar_subscriptions.resolve(created["token"]) is None
    with runtime.session_factory() as session:
        assert session.scalars(select(DelegationOrder)).all() == []


def test_calendar_feed_handles_order_date_window_and_missing_dates(runtime, user_client):
    reg = user_client.post("/api/users/register").json()
    uid, secret = reg["user_id"], reg["user_secret"]
    headers = {"X-User-Id": uid, "X-User-Secret": secret}
    with runtime.session_factory.begin() as session:
        order = make_order(
            user_id=uid,
            category=OrderCategory.FLIGHT,
            target="上海-北京",
            conditions={
                "route": "上海-北京",
                "date_start": "2027-03-01",
                "date_end": "2027-03-03",
            },
        )
        order.status = OrderStatus.WATCHING
        session.add(order)
        no_date = make_order(
            user_id=uid,
            category=OrderCategory.FLIGHT,
            target="无日期草稿",
            conditions={"route": "上海-北京"},
        )
        no_date.status = OrderStatus.WATCHING
        session.add(no_date)
    sub = runtime.calendar_subscriptions.create(uid)
    feed = user_client.get(sub["path"])
    assert feed.status_code == 200
    assert "望航盯守中：上海-北京" in feed.text
    assert "无日期草稿" not in feed.text
