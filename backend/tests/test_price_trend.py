"""价格走势接口测试：按航线/日期集合汇总近 N 天快照、时间升序、归属校验。"""

from datetime import timedelta

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import FlightPriceSnapshot
from app.services.clock import now_utc


def _create_order(client, user_id: str = "u_demo", **spec_overrides) -> dict:
    spec = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14"},
        "quantity": 1,
        "budget_max": 800,
        "user_id": user_id,
        **spec_overrides,
    }
    resp = client.post("/api/orders", json=spec)
    assert resp.status_code == 200, resp.text
    return resp.json()["order"]


def _add_snapshot(session_factory, route: str, date: str, price: int, *, days_ago: float = 0.0, flight_no: str = "MU5108") -> None:
    with session_factory.begin() as session:
        session.add(
            FlightPriceSnapshot(
                route=route,
                date=date,
                min_price=price,
                flight_no=flight_no,
                checked_at=now_utc() - timedelta(days=days_ago),
            )
        )


def test_price_trend_returns_matching_snapshots_in_time_order(client, runtime):
    order = _create_order(client)
    # 匹配：同航线同日期、近 7 天内 3 条
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-14", 900, days_ago=3)
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-14", 760, days_ago=2)
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-14", 820, days_ago=0.5)
    # 不匹配：其他日期 / 其他航线 / 超过 7 天
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-15", 500, days_ago=1)
    _add_snapshot(runtime.session_factory, "北京-上海", "2027-02-14", 400, days_ago=1)
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-14", 300, days_ago=9)

    resp = client.get(f"/api/orders/{order['id']}/price-trend")
    assert resp.status_code == 200
    trend = resp.json()["trend"]
    assert trend["route"] == "福州-成都"
    assert [p["min_price"] for p in trend["points"]] == [900, 760, 820]
    assert trend["low"] == 760
    assert trend["latest"] == 820
    assert trend["points"][0]["flight_no"] == "MU5108"
    assert trend["points"][0]["checked_at_local"]

    # days 参数生效（只看近 1 天 → 仅最后一条）
    recent = client.get(f"/api/orders/{order['id']}/price-trend?days=1").json()["trend"]
    assert [p["min_price"] for p in recent["points"]] == [820]
    # days 越界自动收敛
    assert client.get(f"/api/orders/{order['id']}/price-trend?days=999").json()["trend"]["days"] == 30


def test_price_trend_for_window_order_includes_window_dates(client, runtime):
    order = _create_order(
        client,
        conditions={
            "route": "福州-成都",
            "date_start": "2027-02-15",
            "date_end": "2027-02-17",
        },
    )
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-15", 700, days_ago=1)
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-17", 650, days_ago=1)
    _add_snapshot(runtime.session_factory, "福州-成都", "2027-02-20", 999, days_ago=1)  # 窗口外

    trend = client.get(f"/api/orders/{order['id']}/price-trend").json()["trend"]
    assert sorted(p["date"] for p in trend["points"]) == ["2027-02-15", "2027-02-17"]
    assert trend["low"] == 650


def test_price_trend_empty_when_no_snapshots_or_no_route(client):
    order = _create_order(client)
    trend = client.get(f"/api/orders/{order['id']}/price-trend").json()["trend"]
    assert trend["points"] == [] and trend["low"] is None and trend["latest"] is None

    ticket = _create_order(
        client, target="梵高光影艺术展", category="ticket", conditions={"date": "2026-12-26"}
    )
    ticket_trend = client.get(f"/api/orders/{ticket['id']}/price-trend").json()["trend"]
    assert ticket_trend["points"] == []


def test_price_trend_ownership_enforced(runtime):
    admin = {"X-Admin-Token": runtime.settings.admin_token}
    with TestClient(create_app(runtime=runtime)) as anon:
        a = anon.post("/api/users/register").json()
        b = anon.post("/api/users/register").json()
        ha = {"X-User-Id": a["user_id"], "X-User-Secret": a["user_secret"]}
        hb = {"X-User-Id": b["user_id"], "X-User-Secret": b["user_secret"]}
        payload = {
            "target": "福州-成都",
            "category": "flight",
            "conditions": {"route": "福州-成都", "date": "2027-02-14"},
            "quantity": 1,
            "budget_max": 800,
            "user_id": a["user_id"],
        }
        order = anon.post("/api/orders", json=payload, headers=ha).json()["order"]
        url = f"/api/orders/{order['id']}/price-trend"
        assert anon.get(url).status_code == 401
        assert anon.get(url, headers=hb).status_code == 404
        assert anon.get(url, headers=ha).status_code == 200
        assert anon.get(url, headers=admin).status_code == 200
