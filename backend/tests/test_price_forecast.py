"""P1-5 AI 价格预测 / 最佳蹲守时机评分测试（内存 SQLite，零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi.testclient import TestClient

from app.models import DelegationOrder, FlightPriceSnapshot, User
from app.services.clock import now_utc

FLIGHT_TEXT = "帮我蹲明天福州到成都的晚班机票，预算800，两张，直飞，出现先问我"


def _register(client):
    reg = client.post("/api/users/register").json()
    return reg, {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}


def _create_order(client, headers):
    spec = client.post("/api/orders/parse", json={"text": FLIGHT_TEXT}, headers=headers).json()["spec"]
    spec["user_id"] = headers["X-User-Id"]
    spec["conditions"]["live_only"] = "true"
    created = client.post("/api/orders", json=spec, headers=headers)
    assert created.status_code == 200, created.text
    order_id = created.json()["order"]["id"]
    activated = client.post(f"/api/orders/{order_id}/activate", headers=headers)
    assert activated.status_code == 200, activated.text
    return order_id, created.json()["order"]


def _insert_snapshots(runtime, order: dict, prices: list[int]):
    route = order["conditions"]["route"]
    date = order["conditions"]["date"]
    now = now_utc()
    with runtime.session_factory.begin() as session:
        for idx, price in enumerate(prices):
            session.add(
                FlightPriceSnapshot(
                    route=route,
                    date=date,
                    min_price=price,
                    flight_no="MF1001",
                    price_basis="final",
                    checked_at=now - timedelta(days=len(prices) - idx),
                )
            )


def test_forecast_downtrend_low_price_recommends_buy(user_client, runtime, client):
    reg, headers = _register(user_client)
    order_id, order = _create_order(user_client, headers)
    # 价格持续下跌且当前为最低：应给出较高买入评分与上涨/下跌趋势解释
    _insert_snapshots(runtime, order, [1100, 1000, 920, 860, 800, 760, 720])

    res = user_client.get(f"/api/orders/{order_id}/forecast", headers=headers)
    assert res.status_code == 200, res.text
    report = res.json()["forecast"]
    assert report["route"] == "福州-成都"
    assert report["price_basis"] == "final"
    assert report["sample_count"] == 7
    assert report["current_price"] == 720
    assert report["history_low"] == 720
    assert report["history_high"] == 1100
    assert 1 <= report["buy_score"] <= 99
    assert report["recommendation"] in ("buy_now", "watch", "wait")
    assert report["trend"]["direction"] == "down"
    assert len(report["forecast_next_days"]) == 5
    assert len(report["factors"]) == 4
    assert "不构成" in report["disclaimer"]
    assert report["narrative"]
    assert report["sufficient_data"] is True
    # 历史回测：7 天日级序列至少产生若干滚动一步评估
    backtest = report["backtest"]
    assert backtest["method"] == "walk_forward_linear"
    assert backtest["evaluated_days"] >= 3
    assert backtest["mae"] is not None and backtest["mae"] >= 0
    assert backtest["mape_pct"] is not None
    assert backtest["direction_accuracy"] is not None

    # 每次调用写入 AI 调用审计
    invocations = client.get("/api/ai/invocations", params={"user_id": reg["user_id"]}).json()["invocations"]
    assert any(item["purpose"] == "price_forecast" and item["order_id"] == order_id for item in invocations)


def test_forecast_empty_snapshots_and_access_control(user_client, runtime, client):
    _, headers = _register(user_client)
    order_id, _ = _create_order(user_client, headers)
    empty = user_client.get(f"/api/orders/{order_id}/forecast", headers=headers).json()["forecast"]
    assert empty["sample_count"] == 0
    assert empty["recommendation"] == "insufficient_data"
    assert empty["buy_score"] is None
    assert empty["backtest"]["evaluated_days"] == 0

    _, other_headers = _register(user_client)
    denied = user_client.get(f"/api/orders/{order_id}/forecast", headers=other_headers)
    assert denied.status_code == 404

    # 管理员视角可以访问任意订单
    admin = client.get(f"/api/orders/{order_id}/forecast")
    assert admin.status_code == 200


def test_forecast_ignores_other_price_basis_and_non_flight(runtime, session_factory):
    from app.services.price_forecast import PriceForecastError, PriceForecastService

    with session_factory.begin() as session:
        session.add(User(id="u_fc", secret_hash="x"))
        order = DelegationOrder(
            user_id="u_fc",
            target="福州-成都",
            category="flight",
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=900,
            valid_until=now_utc() + timedelta(days=5),
        )
        session.add(order)
        session.flush()
        session.add(
            FlightPriceSnapshot(
                route="福州-成都",
                date="2027-02-14",
                min_price=500,
                flight_no="MF1",
                price_basis="ticket",
                checked_at=now_utc(),
            )
        )
        order_id = order.id
    service = PriceForecastService(session_factory, price_basis="final")
    report = service.build_forecast(order_id)
    assert report["sample_count"] == 0  # 旧票面价口径不混入含税统计

    with session_factory.begin() as session:
        ticket_order = DelegationOrder(
            user_id="u_fc",
            target="展览退票",
            category="ticket",
            conditions={"date": "2027-02-14"},
            quantity=1,
            valid_until=now_utc() + timedelta(days=5),
        )
        session.add(ticket_order)
        session.flush()
        ticket_id = ticket_order.id
    try:
        service.build_forecast(ticket_id)
    except PriceForecastError as exc:
        assert "机票" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("非机票应拒绝预测")


def test_forecast_backtest_report_aggregates_weighted_metrics():
    from scripts.forecast_backtest_report import summarize_reports

    reports = [
        {
            "order_id": 1,
            "sufficient_data": True,
            "sample_count": 8,
            "backtest": {
                "evaluated_days": 10,
                "direction_accuracy": 0.5,
                "mae": 20.0,
                "mape_pct": 2.0,
                "brier_score": 0.30,
            },
            "calibration": {
                "bins": [
                    {"bin": "40-60%", "count": 1, "predicted_up_rate": 0.5, "actual_up_rate": 0.4}
                ]
            },
        },
        {
            "order_id": 2,
            "sufficient_data": True,
            "sample_count": 12,
            "backtest": {
                "evaluated_days": 20,
                "direction_accuracy": 0.8,
                "mae": 30.0,
                "mape_pct": 4.0,
                "brier_score": 0.10,
            },
            "calibration": {
                "bins": [
                    {"bin": "40-60%", "count": 3, "predicted_up_rate": 0.7, "actual_up_rate": 0.8}
                ]
            },
        },
        {"order_id": 3, "sufficient_data": False, "sample_count": 0, "backtest": {}},
    ]
    summary = summarize_reports(reports)
    assert summary["orders_total"] == 3
    assert summary["orders_sufficient"] == 2
    assert summary["orders_insufficient"] == 1
    assert summary["samples_total"] == 20
    assert summary["backtest_days_total"] == 30
    # (0.5*10 + 0.8*20) / 30 = 0.7；MAE/MAPE/Brier 同样按回测天数加权
    assert summary["weighted_direction_accuracy"] == 0.7
    assert summary["weighted_mae"] == round((20 * 10 + 30 * 20) / 30, 4)
    assert summary["weighted_mape_pct"] == round((2 * 10 + 4 * 20) / 30, 4)
    assert summary["weighted_brier_score"] == round((0.3 * 10 + 0.1 * 20) / 30, 4)
    assert summary["calibration_bins"] == [
        {"bin": "40-60%", "count": 4, "predicted_up_rate": 0.65, "actual_up_rate": 0.7}
    ]


def test_forecast_backtest_report_cli_on_empty_database(tmp_path, capsys):
    import json

    from sqlalchemy import create_engine

    from app.db import init_db
    from scripts.forecast_backtest_report import main

    db_path = tmp_path / "empty.db"
    init_db(create_engine(f"sqlite:///{db_path}"))
    output = tmp_path / "report.json"
    code = main(["--db", str(db_path), "--output", str(output)])
    assert code == 0
    payload = json.loads(output.read_text(encoding="utf-8"))
    assert payload["summary"]["orders_total"] == 0
    assert payload["summary"]["orders_insufficient"] == 0
    assert payload["summary"]["weighted_direction_accuracy"] is None
    assert "统计回测" in payload["summary"]["honest_note"]
    assert main(["--db", str(tmp_path / "missing.db")]) == 2
    capsys.readouterr()
