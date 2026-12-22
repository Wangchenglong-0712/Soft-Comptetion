"""往返/日期组合优化（P-03）测试：Pareto 备选、时段最优、邻近日期价差、权限与免责声明。"""

from __future__ import annotations

from datetime import timedelta

from app.enums import OrderCategory, OrderStatus
from app.models import FlightOfferSnapshot
from app.services.clock import now_utc
from app.services.trip_alternatives import AlternativesError, TripAlternativesService
from tests.factories import make_order


def _seed(session_factory, *, user_id="u_alt", route="福州-成都", date="2027-02-14"):
    now = now_utc()
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            user_id=user_id,
            target=route,
            conditions={"route": route, "date": date, "live_only": "true"},
            quantity=1,
            budget_max=1200,
            valid_until=now + timedelta(days=7),
        )
        session.add(order)
        session.flush()
        order_id = order.id
        rows = [
            # 同一日期：便宜但时间长 vs 贵但快（Pareto 前沿）+ 被支配项
            ("2027-02-14", "MU1001", 700, "21:00", 180, "东航", "直达"),
            ("2027-02-14", "CA1002", 900, "08:00", 120, "国航", "直达"),
            ("2027-02-14", "3U1003", 800, "14:00", 200, "川航", "直达"),
            # 邻近日期更便宜 / 更贵
            ("2027-02-13", "MF2001", 650, "20:00", 180, "厦航", "直达"),
            ("2027-02-15", "ZH2002", 740, "09:00", 190, "深航", "直达"),
            # 过期与售罄、错误口径与更早观察应被过滤/去重
            ("2027-02-14", "MU1001", 999, "21:00", 180, "东航", "直达", now - timedelta(days=60), 9),
            ("2027-02-14", "MU1001", 500, "21:00", 180, "东航", "直达", now - timedelta(days=1), 0),
            ("2027-02-14", "MU1001", 400, "21:00", 180, "东航", "直达", now - timedelta(days=1), 9, "ticket"),
        ]
        for item in rows:
            d, fno, price, dep, dur, airline, journey = item[:7]
            observed = item[7] if len(item) > 7 else now - timedelta(days=1)
            seats = item[8] if len(item) > 8 else 9
            basis = item[9] if len(item) > 9 else "final"
            session.add(
                FlightOfferSnapshot(
                    route=route,
                    date=d,
                    flight_no=fno,
                    airline=airline,
                    journey_type=journey,
                    depart_time=dep,
                    arr_time="",
                    duration_min=dur,
                    cabin_class="经济舱",
                    seats=seats,
                    price=price,
                    price_basis=basis,
                    source="real",
                    observed_at=observed,
                )
            )
    return order_id


def test_alternatives_pareto_slots_nearby_dates_and_disclaimer(session_factory):
    order_id = _seed(session_factory)
    service = TripAlternativesService(session_factory, price_basis="final", history_days=30)
    result = service.build(order_id)
    assert result["based_on"] == "history_estimate"
    assert "不构成" in result["disclaimer"]
    assert result["base_dates"] == ["2027-02-14"]

    by_flight = {c["flight_no"]: c for c in result["candidates"]}
    # 去重取最近观察 + 过滤过期/售罄/错误口径
    assert by_flight["MU1001"]["price"] == 700
    assert by_flight["CA1002"]["price"] == 900
    assert by_flight["MF2001"]["date"] == "2027-02-13"

    pareto_flights = {c["flight_no"] for c in result["pareto"]}
    # 跨日期 Pareto：MF2001(¥650,180) 支配 MU1001(¥700,180)；CA1002(¥900,120) 是更快端点
    assert {"MF2001", "CA1002"} <= pareto_flights
    assert "MU1001" not in pareto_flights
    assert "3U1003" not in pareto_flights  # ¥800 时长 200 被 MU1001/MF2001 支配

    assert result["by_time_slot"]["evening"]["flight_no"] == "MF2001"
    assert result["by_time_slot"]["morning"]["flight_no"] == "ZH2002"
    assert result["by_time_slot"]["afternoon"]["flight_no"] == "3U1003"

    nearby = {item["date"]: item for item in result["nearby_dates"]}
    assert nearby["2027-02-13"]["min_price"] == 650
    assert nearby["2027-02-13"]["delta_vs_base"] == -50
    assert nearby["2027-02-15"]["delta_vs_base"] == 40
    assert len(result["dates_considered"]) == 5


def test_alternatives_api_ownership_and_non_flight(user_client, runtime):
    reg_a = user_client.post("/api/users/register").json()
    headers_a = {"X-User-Id": reg_a["user_id"], "X-User-Secret": reg_a["user_secret"]}
    order_id = _seed(runtime.session_factory, user_id=reg_a["user_id"])
    # 用真实用户订单测试 API 返回结构
    resp = user_client.get(f"/api/orders/{order_id}/alternatives", headers=headers_a)
    assert resp.status_code == 200, resp.text
    body = resp.json()["alternatives"]
    assert body["order_id"] == order_id
    assert body["candidates"]

    reg_b = user_client.post("/api/users/register").json()
    headers_b = {"X-User-Id": reg_b["user_id"], "X-User-Secret": reg_b["user_secret"]}
    assert user_client.get(f"/api/orders/{order_id}/alternatives", headers=headers_b).status_code == 404

    ticket = user_client.post(
        "/api/orders",
        json={
            "target": "艺术展",
            "category": "ticket",
            "conditions": {"date": "2027-02-14"},
            "quantity": 1,
            "user_id": reg_a["user_id"],
            "valid_until": (now_utc() + timedelta(days=5)).isoformat() + "Z",
        },
        headers=headers_a,
    ).json()["order"]
    assert (
        user_client.get(f"/api/orders/{ticket['id']}/alternatives", headers=headers_a).status_code
        == 409
    )


def test_alternatives_rejects_missing_route(session_factory):
    now = now_utc()
    with session_factory.begin() as session:
        order = make_order(
            category=OrderCategory.FLIGHT,
            status=OrderStatus.WATCHING,
            conditions={"date": "2027-02-14"},
            valid_until=now + timedelta(days=2),
        )
        session.add(order)
        session.flush()
        order_id = order.id
    service = TripAlternativesService(session_factory)
    try:
        service.build(order_id)
        raise AssertionError("expected AlternativesError")
    except AlternativesError as exc:
        assert "航线" in str(exc)
