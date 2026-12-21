"""出行提醒助手测试：规则/天气清单、持久化同步、API 增删改与归属、定时推送去重、演示重置。"""

from datetime import datetime, timedelta

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.main import create_app
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightReminder,
    MonitorEvent,
    Receipt,
    TripReminderDispatch,
)
from app.services.clock import now_utc, shanghai_now
from app.services.reminder_assistant import (
    ReminderAssistant,
    build_reminder_specs,
    parse_weather_brief,
    resolve_trip_dates,
)

from factories import make_order


class ReminderRecorder:
    def __init__(self) -> None:
        self.reminders: list[tuple[int, dict]] = []

    def notify(self, order, card) -> None:
        pass

    def notify_blocked(self, order, event, violations) -> None:
        pass

    def notify_reminder(self, order, reminder) -> None:
        self.reminders.append((order.id, dict(reminder)))


class StubWeather:
    def __init__(self, briefs: dict[str, str] | None = None) -> None:
        self.briefs = dict(briefs or {})
        self.calls: list[tuple[str, str]] = []

    def forecast_brief(self, adcode: str, date_str: str) -> str | None:
        self.calls.append((adcode, date_str))
        return self.briefs.get(date_str)


def _make_assistant(
    session_factory,
    notifier,
    clock: dict,
    *,
    quiet: tuple[int, int] | None = None,
    weather=None,
) -> ReminderAssistant:
    return ReminderAssistant(
        session_factory,
        notifier,
        weather_client=weather,
        now_fn=lambda: clock["local"] - timedelta(hours=8),
        local_now_fn=lambda: clock["local"],
        quiet_hours=quiet,
    )


def _executed_flight_order(
    session_factory,
    *,
    date_str: str = "2027-02-14",
    conditions: dict | None = None,
    target: str = "MU5108 福州-成都",
    user_id: str = "u_demo",
) -> int:
    cond = conditions if conditions is not None else {"route": "福州-成都", "date": date_str}
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target=target,
            conditions=cond,
            quantity=2,
            budget_max=800,
            user_id=user_id,
            valid_until=now_utc() + timedelta(days=30),
        )
        session.add(order)
        session.flush()
        return order.id


def _create_executed_via_admin(client, runtime, *, user_id: str = "u_demo", date_str: str = "2027-02-14") -> dict:
    payload = {
        "target": "MU5108 福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": date_str},
        "quantity": 2,
        "budget_max": 800,
        "user_id": user_id,
    }
    resp = client.post("/api/orders", json=payload)
    assert resp.status_code == 200, resp.text
    order = resp.json()["order"]
    with runtime.session_factory.begin() as session:
        session.get(DelegationOrder, order["id"]).status = OrderStatus.EXECUTED
    return order


# ---------- 清单规则（纯函数） ----------


def test_build_reminder_specs_base_items_cover_flight_essentials():
    order = make_order(
        category=OrderCategory.FLIGHT,
        target="MU5108 福州-成都",
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    specs = build_reminder_specs(order, None)
    keys = [s["item_key"] for s in specs]
    assert len(keys) == len(set(keys))
    assert {"id_card", "ticket_info", "power_bank", "liquid_rule", "prohibited_items", "medication"} <= set(keys)
    power = next(s for s in specs if s["item_key"] == "power_bank")
    assert "随身" in power["note"] and "不能托运" in power["note"] and "100Wh" in power["note"]
    assert not any(s["source"] == "weather" for s in specs)
    assert "neck_pillow" not in keys and "return_trip_info" not in keys


def test_build_reminder_specs_weather_driven_items():
    order = make_order(
        category=OrderCategory.FLIGHT,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    cold_rain = {s["item_key"] for s in build_reminder_specs(order, "小雨转多云 8~15°C")}
    assert {"weather_umbrella", "weather_warm_coat"} <= cold_rain
    assert "weather_sun_protection" not in cold_rain

    mild = {s["item_key"] for s in build_reminder_specs(order, "多云 16~22°C")}
    assert "weather_light_jacket" in mild
    assert "weather_warm_coat" not in mild and "weather_umbrella" not in mild

    hot = {s["item_key"] for s in build_reminder_specs(order, "晴 28~35°C")}
    assert "weather_sun_protection" in hot and "weather_warm_coat" not in hot

    # 无温度数字但有雨 / 负温：也能生成对应项
    assert "weather_umbrella" in {s["item_key"] for s in build_reminder_specs(order, "阵雨")}
    assert "weather_warm_coat" in {s["item_key"] for s in build_reminder_specs(order, "小雪 -5~3°C")}
    assert parse_weather_brief("小雨 8~15°C") == {
        "rain": True,
        "low": 8,
        "high": 15,
        "text": "小雨 8~15°C",
    }
    assert parse_weather_brief(None)["rain"] is False


def test_build_reminder_specs_contextual_roundtrip_and_evening_flight():
    order = make_order(
        category=OrderCategory.FLIGHT,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "round_trip": "1",
            "back_date": "2027-02-21",
            "time_pref": "晚",
        },
    )
    specs = {s["item_key"]: s for s in build_reminder_specs(order)}
    assert "return_trip_info" in specs and "2月21日" in specs["return_trip_info"]["note"]
    assert "neck_pillow" in specs


def test_resolve_trip_dates_for_roundtrip_and_window_order(session_factory):
    with session_factory.begin() as session:
        rt_order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="福州-成都 往返",
            user_id="u_demo",
            conditions={
                "route": "福州-成都",
                "date": "2027-02-14",
                "round_trip": "1",
                "back_route": "成都-福州",
                "back_date": "2027-02-21",
            },
        )
        win_order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.EXECUTED,
            target="福州-成都",
            user_id="u_demo",
            conditions={"route": "福州-成都", "date_start": "2027-02-15", "date_end": "2027-02-18"},
        )
        event = MonitorEvent(
            event_id="evt-window-confirm",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"route": "福州-成都", "date": "2027-02-17", "price": 600, "seats": 2},
        )
        session.add_all([rt_order, win_order, event])
        session.flush()
        session.add(
            DecisionCard(
                order_id=win_order.id,
                event_id=event.id,
                title="福州-成都：降价出现！",
                price=600,
                quantity=1,
                deadline_at=now_utc() + timedelta(minutes=15),
                status=CardStatus.CONFIRMED,
            )
        )
        session.flush()

        assert resolve_trip_dates(session, rt_order) == [
            {"date": "2027-02-14", "label": "去程"},
            {"date": "2027-02-21", "label": "回程"},
        ]
        # 灵活日期单：以已确认决策卡对应事件的实际日期为准
        assert resolve_trip_dates(session, win_order) == [{"date": "2027-02-17", "label": ""}]


# ---------- 清单持久化与天气同步 ----------


def test_ensure_checklist_syncs_weather_items_and_preserves_done(session_factory):
    clock = {"local": datetime(2026, 12, 20, 10, 0)}
    weather = StubWeather({"2026-12-22": "小雨 8~15°C"})
    assistant = _make_assistant(session_factory, ReminderRecorder(), clock, weather=weather)
    order_id = _executed_flight_order(session_factory, date_str="2026-12-22")

    payload = assistant.get_reminder_payload(order_id)
    assert payload["weather"] == "小雨 8~15°C"
    assert payload["days_left"] == 2
    assert weather.calls == [("510100", "2026-12-22")]
    by_key = {i["item_key"]: i for i in payload["items"]}
    assert "weather_umbrella" in by_key and "weather_warm_coat" in by_key
    total = payload["total"]

    # 幂等：再次读取不重复插入、id 稳定
    again = assistant.get_reminder_payload(order_id)
    assert again["total"] == total
    assert [i["id"] for i in again["items"]] == [i["id"] for i in payload["items"]]

    # 勾选雨伞
    updated = assistant.set_item_done(order_id, by_key["weather_umbrella"]["id"], True)
    done_map = {i["item_key"]: i["done"] for i in updated["items"]}
    assert done_map["weather_umbrella"] is True
    assert updated["done"] == 1

    # 天气预报转晴热：未勾选的保暖外套被清理，已勾选的雨伞保留，新增防晒项
    weather.briefs["2026-12-22"] = "晴 28~35°C"
    changed = assistant.get_reminder_payload(order_id)
    keys = {i["item_key"]: i for i in changed["items"]}
    assert "weather_warm_coat" not in keys
    assert "weather_umbrella" in keys and keys["weather_umbrella"]["done"] is True
    assert "weather_sun_protection" in keys
    assert changed["weather"] == "晴 28~35°C"


def test_ensure_skips_weather_beyond_forecast_window(session_factory):
    clock = {"local": datetime(2026, 12, 20, 10, 0)}
    weather = StubWeather({"2027-02-14": "晴 20~25°C"})
    assistant = _make_assistant(session_factory, ReminderRecorder(), clock, weather=weather)
    order_id = _executed_flight_order(session_factory, date_str="2027-02-14")

    payload = assistant.get_reminder_payload(order_id)
    assert payload["weather"] is None
    assert weather.calls == []
    assert not any(i["source"] == "weather" for i in payload["items"])


# ---------- 定时推送与去重 ----------


def test_on_trip_booked_pushes_once_and_records_receipt(session_factory):
    clock = {"local": datetime(2026, 12, 20, 10, 0)}
    recorder = ReminderRecorder()
    assistant = _make_assistant(session_factory, recorder, clock)
    order_id = _executed_flight_order(session_factory, date_str="2026-12-22")

    assert assistant.on_trip_booked(order_id) is True
    assert len(recorder.reminders) == 1
    pushed = recorder.reminders[0][1]
    assert pushed["stage"] == "booked" and pushed["order_id"] == order_id
    assert "出行清单已准备好" in pushed["title"]
    assert pushed["total"] >= 10 and pushed["items"]

    # 幂等：重复触发不重复推送/写回执
    assert assistant.on_trip_booked(order_id) is False
    assert len(recorder.reminders) == 1
    with session_factory() as session:
        dispatches = session.scalars(select(TripReminderDispatch)).all()
        assert [(d.stage, d.trip_date) for d in dispatches] == [("booked", "")]
        receipts = session.scalars(select(Receipt)).all()
        assert [r.action for r in receipts].count(ReceiptAction.TRIP_REMINDER) == 1


def test_quiet_hours_defers_booked_reminder_until_tick(session_factory):
    clock = {"local": datetime(2026, 12, 20, 23, 30)}
    recorder = ReminderRecorder()
    assistant = _make_assistant(
        session_factory, recorder, clock, quiet=(23, 7)
    )
    order_id = _executed_flight_order(session_factory, date_str="2026-12-25")

    assert assistant.on_trip_booked(order_id) is False
    assert recorder.reminders == []
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}
    with session_factory() as session:
        assert session.scalars(select(TripReminderDispatch)).all() == []

    # 07:00 出免打扰：顺延推送订票成功提醒，且只推一次
    clock["local"] = datetime(2026, 12, 21, 7, 0)
    stats = assistant.tick()
    assert stats == {"booked": 1, "eve": 0, "day": 0}
    assert [r[1]["stage"] for r in recorder.reminders] == ["booked"]
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}


def test_tick_sends_eve_and_day_reminders_once(session_factory):
    clock = {"local": datetime(2026, 12, 20, 10, 0)}
    recorder = ReminderRecorder()
    assistant = _make_assistant(session_factory, recorder, clock)
    order_id = _executed_flight_order(session_factory, date_str="2026-12-21")

    assert assistant.on_trip_booked(order_id) is True
    assert [r[1]["stage"] for r in recorder.reminders] == ["booked"]

    # 12-20 10:00：明天出发 → eve
    assert assistant.tick() == {"booked": 0, "eve": 1, "day": 0}
    eve = recorder.reminders[-1][1]
    assert eve["stage"] == "eve" and "明天出发" in eve["title"]
    assert eve["trip_date"] == "2026-12-21"
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}

    # 出发当天 05:59：太早不推；06:00 后推 day
    clock["local"] = datetime(2026, 12, 21, 5, 59)
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}
    clock["local"] = datetime(2026, 12, 21, 6, 0)
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 1}
    day_rem = recorder.reminders[-1][1]
    assert day_rem["stage"] == "day" and "今天出发" in day_rem["title"]
    assert "提前 2 小时" in day_rem["body"] and "充电宝" in day_rem["body"]
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}


def test_tick_roundtrip_reminds_each_leg_with_label(session_factory):
    clock = {"local": datetime(2026, 12, 20, 10, 0)}
    recorder = ReminderRecorder()
    assistant = _make_assistant(session_factory, recorder, clock)
    order_id = _executed_flight_order(
        session_factory,
        target="福州-成都 往返",
        conditions={
            "route": "福州-成都",
            "date": "2026-12-21",
            "round_trip": "1",
            "back_route": "成都-福州",
            "back_date": "2026-12-22",
        },
    )
    assert assistant.on_trip_booked(order_id) is True

    # 12-20：去程明天 → eve（去程）
    assert assistant.tick() == {"booked": 0, "eve": 1, "day": 0}
    rem = recorder.reminders[-1][1]
    assert rem["leg_label"] == "去程" and "去程" in rem["title"]

    # 12-21 07:00：去程今天（day）+ 回程明天（eve）
    clock["local"] = datetime(2026, 12, 21, 7, 0)
    assert assistant.tick() == {"booked": 0, "eve": 1, "day": 1}
    new_stages = {(r[1]["stage"], r[1]["leg_label"], r[1]["trip_date"]) for r in recorder.reminders[1:]}
    assert ("day", "去程", "2026-12-21") in new_stages
    assert ("eve", "回程", "2026-12-22") in new_stages


def test_past_trip_orders_do_not_receive_stale_reminders(session_factory):
    clock = {"local": datetime(2026, 12, 25, 10, 0)}
    recorder = ReminderRecorder()
    assistant = _make_assistant(session_factory, recorder, clock)
    order_id = _executed_flight_order(session_factory, date_str="2026-12-20")

    assert assistant.on_trip_booked(order_id) is False
    assert assistant.tick() == {"booked": 0, "eve": 0, "day": 0}
    assert recorder.reminders == []


# ---------- API：清单 / 自定义项 / 归属 ----------


def test_reminders_api_ready_for_executed_flight_only(client, runtime):
    flight = _create_executed_via_admin(client, runtime)
    resp = client.get(f"/api/orders/{flight['id']}/reminders")
    assert resp.status_code == 200
    rem = resp.json()["reminder"]
    assert rem["order_id"] == flight["id"]
    assert rem["total"] >= 10 and rem["done"] == 0 and rem["remaining"] == rem["total"]
    assert rem["trip_dates"] == [{"date": "2027-02-14", "label": ""}]
    keys = {i["item_key"] for i in rem["items"]}
    assert {"id_card", "power_bank"} <= keys
    assert all(i["category_label"] for i in rem["items"])
    assert rem["schedule"][0]["stage"] == "booked" and rem["schedule"][0]["status"] == "pending"
    assert {"eve", "day"} <= {s["stage"] for s in rem["schedule"]}

    # 幂等读取
    again = client.get(f"/api/orders/{flight['id']}/reminders").json()["reminder"]
    assert again["total"] == rem["total"]
    assert [i["id"] for i in again["items"]] == [i["id"] for i in rem["items"]]

    # 未成交机票单 / 非机票单 → 409；不存在 → 404
    watching = client.post(
        "/api/orders",
        json={
            "target": "MU5209 福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-02-15"},
            "quantity": 1,
            "budget_max": 800,
            "user_id": "u_demo",
        },
    ).json()["order"]
    assert client.get(f"/api/orders/{watching['id']}/reminders").status_code == 409

    ticket = client.post(
        "/api/orders",
        json={
            "target": "梵高光影艺术展",
            "category": "ticket",
            "conditions": {"date": "2027-02-20"},
            "quantity": 1,
            "budget_max": 200,
            "user_id": "u_demo",
        },
    ).json()["order"]
    with runtime.session_factory.begin() as session:
        session.get(DelegationOrder, ticket["id"]).status = OrderStatus.EXECUTED
    assert client.get(f"/api/orders/{ticket['id']}/reminders").status_code == 409
    assert client.get("/api/orders/9999/reminders").status_code == 404


def test_reminders_api_custom_item_add_toggle_delete_and_validation(client, runtime):
    flight = _create_executed_via_admin(client, runtime)
    oid = flight["id"]
    base = client.get(f"/api/orders/{oid}/reminders").json()["reminder"]

    created = client.post(
        f"/api/orders/{oid}/reminders/items",
        json={"title": "  转换插头  ", "note": "欧标"},
    )
    assert created.status_code == 200, created.text
    rem = created.json()["reminder"]
    custom = [i for i in rem["items"] if i["source"] == "user"]
    assert len(custom) == 1 and custom[0]["title"] == "转换插头" and custom[0]["note"] == "欧标"
    assert custom[0]["category_label"] == "其他随身"
    item_id = custom[0]["id"]
    assert rem["total"] == base["total"] + 1

    # 重复标题（忽略空白）→ 409
    assert (
        client.post(f"/api/orders/{oid}/reminders/items", json={"title": "转换 插头"}).status_code
        == 409
    )

    # 系统项可勾选「已准备」
    system_item = next(i for i in base["items"] if i["item_key"] == "id_card")
    toggled = client.patch(
        f"/api/orders/{oid}/reminders/items/{system_item['id']}", json={"done": True}
    )
    assert toggled.status_code == 200
    payload = toggled.json()["reminder"]
    assert next(i for i in payload["items"] if i["id"] == system_item["id"])["done"] is True
    assert payload["done"] == 1

    # 重新 GET 保留勾选状态
    again = client.get(f"/api/orders/{oid}/reminders").json()["reminder"]
    assert next(i for i in again["items"] if i["id"] == system_item["id"])["done"] is True

    # 系统项不可删除（409）；自定义项可删除（200）
    assert client.delete(f"/api/orders/{oid}/reminders/items/{system_item['id']}").status_code == 409
    deleted = client.delete(f"/api/orders/{oid}/reminders/items/{item_id}")
    assert deleted.status_code == 200
    assert all(i["id"] != item_id for i in deleted.json()["reminder"]["items"])
    assert client.patch(f"/api/orders/{oid}/reminders/items/99999", json={"done": True}).status_code == 404
    assert client.delete(f"/api/orders/{oid}/reminders/items/99999").status_code == 404

    # 入参校验
    assert client.post(f"/api/orders/{oid}/reminders/items", json={"title": "   "}).status_code == 422
    assert client.post(f"/api/orders/{oid}/reminders/items", json={"title": "x" * 41}).status_code == 422
    assert client.post(f"/api/orders/{oid}/reminders/items", json={"title": "ok", "note": "n" * 121}).status_code == 422
    assert (
        client.patch(f"/api/orders/{oid}/reminders/items/{system_item['id']}", json={"done": "maybe"}).status_code
        == 422
    )


def test_reminders_api_custom_item_limit(client, runtime):
    oid = _create_executed_via_admin(client, runtime)["id"]
    for index in range(20):
        assert (
            client.post(f"/api/orders/{oid}/reminders/items", json={"title": f"自定义物品{index}"}).status_code
            == 200
        )
    assert (
        client.post(f"/api/orders/{oid}/reminders/items", json={"title": "第二十一项"}).status_code == 409
    )


def test_reminders_ownership_enforced(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        a = anon.post("/api/users/register").json()
        b = anon.post("/api/users/register").json()
        ha = {"X-User-Id": a["user_id"], "X-User-Secret": a["user_secret"]}
        hb = {"X-User-Id": b["user_id"], "X-User-Secret": b["user_secret"]}
        payload = {
            "target": "MU5108 福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-02-14"},
            "quantity": 1,
            "budget_max": 800,
            "user_id": a["user_id"],
        }
        order = anon.post("/api/orders", json=payload, headers=ha).json()["order"]
        with runtime.session_factory.begin() as session:
            session.get(DelegationOrder, order["id"]).status = OrderStatus.EXECUTED
        url = f"/api/orders/{order['id']}/reminders"

        assert anon.get(url).status_code == 401
        assert anon.get(url, headers=hb).status_code == 404
        assert anon.post(f"{url}/items", json={"title": "泳衣"}, headers=hb).status_code == 404
        ok = anon.get(url, headers=ha)
        assert ok.status_code == 200
        item_id = ok.json()["reminder"]["items"][0]["id"]
        assert anon.patch(f"{url}/items/{item_id}", json={"done": True}, headers=hb).status_code == 404
        assert anon.delete(f"{url}/items/{item_id}", headers=hb).status_code == 404
        assert anon.post(f"{url}/items", json={"title": "泳衣"}, headers=ha).status_code == 200


def test_confirm_flight_card_triggers_reminder_ws_and_receipt(client, runtime):
    """真实闭环：确认机票降价卡成交 → 立即推送出行清单提醒（WS）+ 落回执，清单可读。"""
    spec = client.post(
        "/api/orders/parse",
        json={"text": "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张"},
    ).json()["spec"]
    spec["user_id"] = "u_demo"
    order = client.post("/api/orders", json=spec).json()["order"]
    assert client.post(f"/api/orders/{order['id']}/activate").status_code == 200

    token = runtime.settings.admin_token
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "admin_token": token})
        assert ws.receive_json()["role"] == "admin"

        assert client.post("/api/demo/inject/flight_price_drop").status_code == 200
        seen: list[dict] = []
        for _ in range(10):
            seen.append(ws.receive_json())
            if {m["type"] for m in seen} >= {"event", "card"}:
                break
        card_id = next(m["card"]["id"] for m in seen if m["type"] == "card")

        assert client.post(f"/api/cards/{card_id}/confirm").status_code == 200
        got: list[dict] = []
        for _ in range(12):
            msg = ws.receive_json()
            got.append(msg)
            if msg["type"] == "reminder":
                break

    reminder_msg = next(m["reminder"] for m in got if m["type"] == "reminder")
    assert reminder_msg["stage"] == "booked"
    assert reminder_msg["order_id"] == order["id"]
    assert "出行清单" in reminder_msg["title"]
    assert any(m["type"] == "card_update" for m in got)

    payload = client.get(f"/api/orders/{order['id']}/reminders").json()["reminder"]
    assert payload["total"] >= 10
    booked = next(s for s in payload["schedule"] if s["stage"] == "booked")
    assert booked["status"] == "sent" and booked["sent_at_local"]
    receipts = client.get(f"/api/orders/{order['id']}/receipts").json()["receipts"]
    assert "trip_reminder" in [r["action"] for r in receipts]


def test_demo_reset_clears_reminders_and_dispatches(client, runtime):
    oid = _create_executed_via_admin(
        client, runtime, date_str=(shanghai_now().date() + timedelta(days=5)).isoformat()
    )["id"]
    assert client.get(f"/api/orders/{oid}/reminders").status_code == 200
    assert runtime.reminder_assistant.on_trip_booked(oid) is True
    with runtime.session_factory() as session:
        assert session.scalars(select(FlightReminder)).all()
        assert session.scalars(select(TripReminderDispatch)).all()

    assert client.post("/api/demo/reset").status_code == 200
    with runtime.session_factory() as session:
        assert session.scalars(select(FlightReminder)).all() == []
        assert session.scalars(select(TripReminderDispatch)).all() == []
        assert session.scalars(select(Receipt)).all() == []
    assert client.get(f"/api/orders/{oid}/reminders").status_code == 404
