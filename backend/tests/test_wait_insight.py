"""等待洞察 / What-if 测试（W3 创新点 12，本地确定性、零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.engines.monitor_engine import MonitorEngine
from app.engines.order_parser import OrderParser
from app.engines.rule_engine import RuleEngine
from app.enums import (
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.main import create_app
from app.models import (
    DelegationOrder,
    FlightOfferSnapshot,
    FlightPriceSnapshot,
    InsightReport,
    MonitorEvent,
    Receipt,
)
from app.services.clock import now_utc, shanghai_now
from app.services.real_flight import RealFlightPoller
from app.services.wait_insight import DISCLAIMER, WaitInsightService

from test_real_flight import FakeFlyAISource, _flight, _watching_order_id


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> datetime:
        self.now = self.now + timedelta(**kwargs)
        return self.now


NOW = datetime(2026, 12, 21, 10, 0, 0)


def _offer(
    session_factory,
    *,
    route: str = "福州-成都",
    date: str = "2027-02-14",
    flight_no: str = "CA1001",
    price: int = 700,
    days_ago: float = 1,
    airline: str = "国航",
    journey: str = "直达",
    depart: str = "20:00",
    cabin: str = "经济舱",
    seats: int | None = 9,
    observed_at: datetime | None = None,
) -> None:
    with session_factory.begin() as session:
        session.add(
            FlightOfferSnapshot(
                route=route,
                date=date,
                flight_no=flight_no,
                airline=airline,
                journey_type=journey,
                depart_time=depart,
                cabin_class=cabin,
                seats=seats,
                price=price,
                source="test",
                observed_at=observed_at or (NOW - timedelta(days=days_ago)),
            )
        )


def _order(
    session_factory,
    *,
    user_id: str = "u_demo",
    budget: int | None = 800,
    conditions: dict | None = None,
    status: OrderStatus = OrderStatus.WATCHING,
    quantity: int = 1,
    created_at: datetime | None = None,
    target: str = "福州-成都",
) -> int:
    from factories import make_order

    with session_factory.begin() as session:
        order = make_order(
            user_id=user_id,
            target=target,
            category=OrderCategory.FLIGHT,
            status=status,
            budget_max=budget,
            quantity=quantity,
            conditions=conditions or {"route": "福州-成都", "date": "2027-02-14"},
            valid_until=now_utc() + timedelta(days=10),
        )
        if created_at is not None:
            order.created_at = created_at
        session.add(order)
        session.flush()
        return order.id


def _service(session_factory, notifier=None, **kwargs) -> WaitInsightService:
    return WaitInsightService(
        session_factory,
        notifier,
        now_fn=FakeClock(NOW),
        **kwargs,
    )


def _by_id(report: dict, suggestion_id: str) -> dict:
    return next(s for s in report["what_if"] if s["id"] == suggestion_id)


def _dimensions(report: dict) -> set[str]:
    return {s["dimension"] for s in report["what_if"]}


# ---------- 归因：与规则引擎口径一致 ----------


def test_attribution_counts_each_rule_consistently(session_factory):
    order_id = _order(
        session_factory,
        budget=500,
        quantity=2,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "direct_only": "true",
            "time_pref": "晚",
            "airline": "国航",
            "cabin": "economy",
            "flight_no": "CA1001",
        },
    )
    base = dict(route="福州-成都", date="2027-02-14", flight_no="CA1001", airline="国航", cabin="经济舱")
    # 命中（满足全部条件）
    _offer(session_factory, **base, price=480, days_ago=1)
    # 仅预算不满足
    _offer(session_factory, **base, price=620, days_ago=2)
    # 仅日期不满足
    _offer(session_factory, **{**base, "date": "2027-02-15"}, price=480, days_ago=2)
    # 仅直飞不满足（中转）
    _offer(session_factory, **{**base, "journey": "中转"}, price=480, days_ago=2)
    # 仅时段不满足（早班）
    _offer(session_factory, **{**base, "depart": "09:00"}, price=480, days_ago=2)
    # 仅航司不满足
    _offer(session_factory, **{**base, "airline": "东航"}, price=480, days_ago=2)
    # 仅余票不满足
    _offer(session_factory, **base, price=480, seats=0, days_ago=2)
    # 仅舱等不满足
    _offer(session_factory, **{**base, "cabin": "商务舱"}, price=480, days_ago=2)
    # 仅航班号不满足
    _offer(session_factory, **{**base, "flight_no": "CA9999"}, price=480, days_ago=2)

    report = _service(session_factory).build_report(order_id, trigger="manual", persist=True)
    attribution = report["attribution"]
    assert attribution["total_candidates"] == 9
    assert attribution["matched_count"] == 1
    assert attribution["blocked_count"] == 8
    rules = attribution["rules"]
    for dim in ("budget", "date", "direct", "time", "airline", "seats", "cabin", "flight_no"):
        assert rules[dim]["blocked_count"] == 1, dim
        assert rules[dim]["latest"] is not None
        assert rules[dim]["message"]
    for item in attribution["primary"]:
        assert item["count"] == 1
    assert {item["key"] for item in attribution["primary"]} == {
        "budget", "date", "direct", "time", "airline", "seats", "cabin", "flight_no"
    }
    assert attribution["last_blocked"]["blocked_by"]

    # 与 RuleEngine 的直接判定交叉验证：预算/余票/时段三个维度
    engine = RuleEngine(now_fn=lambda: datetime(9999, 1, 1))
    from app.models import DelegationOrder as _Order

    view = _Order(
        target="福州-成都",
        category=OrderCategory.FLIGHT,
        conditions={"route": "福州-成都", "date": "2027-02-14", "time_pref": "晚"},
        quantity=2,
        budget_max=500,
        valid_until=now_utc() + timedelta(days=1),
        allowed_channels=["official"],
    )
    for payload in (
        {"price": 620, "seats": 2, "depart_time": "20:00"},
        {"price": 480, "seats": 0, "depart_time": "20:00"},
        {"price": 480, "seats": 2, "depart_time": "09:00"},
    ):
        result = engine.evaluate(
            view,
            {
                "source": "flight",
                "channel": "official",
                "type": "price_drop",
                "payload": {
                    "flight_no": "CA1001",
                    "route": "福州-成都",
                    "date": "2027-02-14",
                    **payload,
                },
            },
        )
        assert result.passed is False


def test_history_candidates_merge_three_sources_dedupe_and_window(session_factory):
    order_id = _order(session_factory)
    # 1) 报价明细 + 同日同航班同价的最低快照应被去重（保留明细属性）
    _offer(session_factory, price=840, flight_no="CA1001", days_ago=1)
    with session_factory.begin() as session:
        session.add(
            FlightPriceSnapshot(
                route="福州-成都",
                date="2027-02-14",
                min_price=840,
                flight_no="CA1001",
                checked_at=NOW - timedelta(days=1),
            )
        )
        session.add(
            FlightPriceSnapshot(
                route="福州-成都",
                date="2027-02-15",
                min_price=760,
                flight_no="MU2002",
                checked_at=NOW - timedelta(days=2),
            )
        )
        # 2) 历史事件（与快照不同日期）
        session.add(
            MonitorEvent(
                event_id="evt-hist-1",
                source=EventSource.FLIGHT,
                channel=EventChannel.OFFICIAL,
                type=EventType.PRICE_DROP,
                payload={
                    "flight_no": "3U3003",
                    "route": "福州-成都",
                    "date": "2027-02-16",
                    "price": 700,
                    "seats": 3,
                    "airline": "川航",
                    "journey_type": "中转",
                    "depart_time": "18:00",
                },
                occurred_at=NOW - timedelta(days=3),
            )
        )
        # 3) 超窗旧数据（15 天前）默认不纳入
        session.add(
            FlightPriceSnapshot(
                route="福州-成都",
                date="2027-02-14",
                min_price=400,
                flight_no="OLD001",
                checked_at=NOW - timedelta(days=15),
            )
        )
    _offer(session_factory, price=410, flight_no="OLD002", days_ago=20)

    report = _service(session_factory).build_report(order_id, persist=True)
    history = report["history"]
    assert history["days"] == 14
    assert history["candidate_count"] == 3
    assert history["sources"] == {"offer_snapshot": 1, "price_snapshot": 1, "event": 1}
    # 报价明细优先：840 的 CA1001 保留了航司/直飞属性，且同日同价快照没有重复计数
    rules = report["attribution"]["rules"]
    assert rules["budget"]["blocked_count"] == 1
    assert rules["budget"]["latest"]["price"] == 840
    assert rules["budget"]["latest"]["airline"] == "国航"  # 去重后保留明细属性
    assert rules["date"]["blocked_count"] == 2  # 另两条不在当前出发日


def test_report_disclaimer_deterministic_and_persisted(session_factory):
    order_id = _order(session_factory)
    _offer(session_factory, price=840, days_ago=1)
    service = _service(session_factory)
    first = service.build_report(order_id, trigger="manual", persist=True)
    second = service.build_report(order_id, trigger="manual", persist=True)

    assert "基于历史估算" in first["disclaimer"]
    assert "不构成保证" in first["disclaimer"]
    assert first["disclaimer"] == DISCLAIMER
    assert first["is_estimate"] is True
    assert first["report_id"] != second["report_id"]
    # 除报告 id 与触发时间外，计算结果确定性可复现
    ignore = {"report_id"}
    assert {k: v for k, v in first.items() if k not in ignore} == {
        k: v for k, v in second.items() if k not in ignore
    }
    with session_factory() as session:
        rows = session.scalars(select(InsightReport).where(InsightReport.order_id == order_id)).all()
        assert len(rows) == 2
        assert rows[0].trigger == "manual"
        assert rows[0].payload["disclaimer"] == DISCLAIMER


# ---------- What-if：预算 / 日期 / 直飞→中转 / 时段 / 航司 / 组合 ----------


def test_what_if_dimensions_hits_latest_and_combos(session_factory):
    order_id = _order(
        session_factory,
        budget=800,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "direct_only": "true",
            "time_pref": "晚",
            "airline": "国航",
        },
    )
    # 基线命中 1 条：780 直达晚班国航
    _offer(session_factory, price=780, days_ago=3)
    # 预算 +5% 命中
    _offer(session_factory, price=840, flight_no="CA1002", days_ago=2)
    # 预算 +10% 仍不够
    _offer(session_factory, price=900, flight_no="CA1003", days_ago=2)
    # 日期 +1 命中
    _offer(session_factory, date="2027-02-15", price=760, flight_no="CA1004", days_ago=1)
    # 接受中转命中
    _offer(session_factory, price=620, flight_no="3U6001", journey="中转", days_ago=1)
    # 放宽时段命中
    _offer(session_factory, price=650, flight_no="CA1005", depart="08:00", days_ago=1)
    # 放宽航司命中
    _offer(session_factory, price=660, flight_no="MU1006", airline="东航", days_ago=1)
    # 同时被直飞/时段/航司卡住（组合放宽才命中）
    _offer(
        session_factory,
        price=700,
        flight_no="3U6002",
        journey="中转",
        depart="08:30",
        airline="川航",
        days_ago=1,
    )

    report = _service(session_factory, history_days=14).build_report(order_id)
    current = report["current"]
    assert current["hits"] == 1
    dims = _dimensions(report)
    assert {"budget", "date", "direct", "time", "airline", "combo"}.issubset(dims)
    transfer = _by_id(report, "allow_transfer")
    assert "transfer" in transfer["tags"]
    assert "中转" in transfer["title"]

    budget_up_5 = _by_id(report, "budget_up_5")
    assert budget_up_5["patch"] == {"budget_max": 840}
    assert budget_up_5["hits"] == 2  # 780 + 840
    assert budget_up_5["delta_hits"] == 1
    assert budget_up_5["latest_hit"]["price"] == 840
    assert budget_up_5["latest_hit"]["date"] == "2027-02-14"

    budget_up_10 = _by_id(report, "budget_up_10")
    assert budget_up_10["patch"] == {"budget_max": 880}  # 800×1.1 精确为 880，不是 881
    assert budget_up_10["hits"] == 2

    date_plus = _by_id(report, "date_plus_1")
    assert date_plus["patch"] == {"date": "2027-02-15"}
    # 单日平移会替换原出发日：2/15 上满足其余条件的只有 760 一条
    assert date_plus["hits"] == 1
    assert date_plus["latest_hit"]["price"] == 760

    window_3 = _by_id(report, "date_window_3")
    assert window_3["patch"]["date"] is None
    assert window_3["patch"]["date_start"] == "2027-02-13"
    assert window_3["patch"]["date_end"] == "2027-02-15"
    assert window_3["hits"] == 2  # 原 2/14 的 780 + 2/15 的 760

    assert transfer["applicable"] is True
    assert transfer["hits"] == 2  # 780 + 中转 620
    assert transfer["latest_hit"]["price"] == 620
    assert _by_id(report, "clear_time_pref")["hits"] == 2
    assert _by_id(report, "clear_airline")["hits"] == 2

    combos = {c["id"]: c for c in report["combos"]}
    assert "combo_budget_transfer" in combos
    assert "combo_budget_date" in combos
    assert "combo_relax_all" in combos
    assert combos["combo_budget_transfer"]["hits"] == 3  # 780 + 840 + 620（700 仍被时段/航司卡）
    assert combos["combo_budget_date"]["hits"] == 3  # 预算 880 + 3 天窗口：780 + 840 + 760
    assert combos["combo_relax_all"]["hits"] == 7  # 组合放宽命中更多
    assert combos["combo_relax_all"]["is_combo"] is True
    assert combos["combo_relax_all"]["hits"] > budget_up_5["hits"]

    # 所有 what_if 均带估算标记与可复现说明；推荐按增益排序
    assert all(item["is_estimate"] is True for item in report["what_if"])
    assert all("history" in report and report["history"]["candidate_count"] == 8 for _ in [0])
    assert report["recommendations"]
    assert report["recommendations"][0]["id"] == "combo_relax_all"
    assert "历史" in report["summary"]


def test_budget_recent_low_suggestion(session_factory):
    order_id = _order(session_factory, budget=500)
    _offer(session_factory, price=560, days_ago=2)
    _offer(session_factory, price=540, flight_no="CA1002", days_ago=10)  # 近 14 天但超出近 7 天

    report = _service(session_factory).build_report(order_id)
    recent_low = _by_id(report, "budget_recent_low")
    assert recent_low["patch"] == {"budget_max": 560}
    assert recent_low["hits"] == 2  # 560 与 540 都进入 560 预算内
    assert recent_low["latest_hit"]["price"] == 560  # 最近一次为 2 天前的 560
    assert _by_id(report, "budget_up_5")["patch"] == {"budget_max": 525}
    assert _by_id(report, "budget_up_10")["patch"] == {"budget_max": 550}
    assert _by_id(report, "budget_up_5")["hits"] == 0
    assert _by_id(report, "budget_up_10")["hits"] == 1  # 550 可命中 10 天前的 540
    assert recent_low["hit_count"] == 2
    assert recent_low["delta_hits"] == 2


def test_date_window_expansion_simulations(session_factory):
    order_id = _order(
        session_factory,
        budget=800,
        conditions={
            "route": "福州-成都",
            "date_start": "2027-02-14",
            "date_end": "2027-02-15",
        },
    )
    _offer(session_factory, date="2027-02-13", price=700, flight_no="CA1301", days_ago=1)
    _offer(session_factory, date="2027-02-14", price=900, flight_no="CA1401", days_ago=1)
    _offer(session_factory, date="2027-02-16", price=750, flight_no="CA1601", days_ago=1)

    report = _service(session_factory).build_report(order_id)
    start = _by_id(report, "date_expand_start")
    end = _by_id(report, "date_expand_end")
    both = _by_id(report, "date_expand_both")
    assert start["patch"] == {"date_start": "2027-02-13", "date_end": "2027-02-15"}
    assert end["patch"] == {"date_start": "2027-02-14", "date_end": "2027-02-16"}
    assert both["patch"] == {"date_start": "2027-02-13", "date_end": "2027-02-16"}
    assert start["hits"] == 1 and end["hits"] == 1 and both["hits"] == 2
    assert "date" not in both["patch"]  # 窗口条件；OrderService 会清理旧单日 date


def test_transfer_simulation_marked_not_applicable_when_not_direct_only(session_factory):
    order_id = _order(
        session_factory,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    _offer(session_factory, price=700, journey="中转")
    report = _service(session_factory).build_report(order_id)
    transfer = _by_id(report, "allow_transfer")
    assert transfer["applicable"] is False
    assert transfer["hits"] == report["current"]["hits"] == 1
    assert transfer["id"] not in [s["id"] for s in report["recommendations"]]


def test_apply_texts_parse_back_to_semantically_equivalent_patches(session_factory):
    """建议里给用户确认的 apply_text 可被现有改单解析器（无 LLM 规则模式）还原。"""
    order_id = _order(
        session_factory,
        budget=800,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "direct_only": "true",
            "time_pref": "晚",
            "airline": "国航",
            "cabin": "economy",
            "flight_no": "CA1001",
        },
    )
    _offer(session_factory, price=860)
    report = _service(session_factory).build_report(order_id)
    parser = OrderParser(None)
    ctx = {
        "target": "福州-成都",
        "category": "flight",
        "conditions": {"route": "福州-成都", "date": "2027-02-14", "direct_only": "true", "time_pref": "晚"},
        "quantity": 1,
        "budget_max": 800,
    }
    for suggestion in report["what_if"]:
        if not suggestion["applicable"]:
            continue
        parsed = parser.parse_update(suggestion["apply_text"], ctx)
        expected = OrderParser._normalize_patch(suggestion["patch"])
        # 窗口 patch 解析结果可能额外带 date=None（与 OrderService 的互斥清理等价）
        for key, value in expected.items():
            assert parsed.patch.get(key) == value, (suggestion["id"], suggestion["apply_text"], parsed.patch)
        if "date_start" in expected and "date_end" in expected:
            assert parsed.patch.get("date") is None or "date" not in parsed.patch
    # 单独验证回程日期 apply_text 不误改出发日期
    assert parser.parse_update("回程改到 2月21日", ctx).patch == {"back_date": "2027-02-21"}


# ---------- 只读估算 & 确认后走现有改单接口 ----------


def test_insights_api_permissions_non_flight_and_no_auto_update(runtime):
    from app.services.user_service import UserService

    service = UserService(runtime.session_factory)
    uid_a, secret_a = service.register()
    uid_b, secret_b = service.register()
    order_id = _order(
        runtime.session_factory,
        user_id=uid_a,
        budget=800,
        conditions={"route": "福州-成都", "date": "2027-02-14", "direct_only": "true"},
    )
    _offer(runtime.session_factory, price=840, days_ago=0, observed_at=now_utc())
    ticket_id = _order(
        runtime.session_factory,
        user_id=uid_a,
        conditions={"date": "2026-12-26"},
        target="艺术展",
    )
    with runtime.session_factory.begin() as session:
        session.get(DelegationOrder, ticket_id).category = OrderCategory.TICKET
    creds_a = {"X-User-Id": uid_a, "X-User-Secret": secret_a}
    creds_b = {"X-User-Id": uid_b, "X-User-Secret": secret_b}
    admin_headers = {"X-Admin-Token": runtime.settings.admin_token}

    with TestClient(create_app(runtime=runtime)) as anon:
        assert anon.get(f"/api/orders/{order_id}/insights").status_code == 401
        ok = anon.get(f"/api/orders/{order_id}/insights", headers=creds_a)
        assert ok.status_code == 200, ok.text
        data = ok.json()
        assert data["order_id"] == order_id
        assert data["trigger"] == "manual"
        assert data["disclaimer"] == DISCLAIMER
        assert "attribution" in data and "what_if" in data and "combos" in data
        assert _dimensions(data) >= {"budget", "date", "direct"}
        # 非本人按 404 处理；非机票单 409；不存在 404
        assert anon.get(f"/api/orders/{order_id}/insights", headers=creds_b).status_code == 404
        assert anon.get(f"/api/orders/{ticket_id}/insights", headers=creds_a).status_code == 409
        assert anon.get("/api/orders/99999/insights", headers=admin_headers).status_code == 404

        # 只读：查看报告不会自动修改委托条件、不会写 UPDATED 回执
        order = anon.get(f"/api/orders/{order_id}", headers=creds_a).json()["order"]
        assert order["budget_max"] == 800
        assert order["conditions"]["direct_only"] == "true"
        receipts = anon.get(f"/api/orders/{order_id}/receipts", headers=creds_a).json()["receipts"]
        assert receipts == []

    with runtime.session_factory() as session:
        reports = session.scalars(select(InsightReport).where(InsightReport.order_id == order_id)).all()
        assert len(reports) == 1 and reports[0].trigger == "manual"


def test_adopt_insight_uses_existing_update_route_and_audit_chain(runtime):
    order_id = _order(
        runtime.session_factory,
        budget=800,
        conditions={"route": "福州-成都", "date": "2027-02-14", "direct_only": "true"},
    )
    _offer(runtime.session_factory, price=620, journey="中转", days_ago=0, observed_at=now_utc())
    _offer(
        runtime.session_factory,
        price=840,
        flight_no="CA1002",
        days_ago=0,
        observed_at=now_utc(),
    )
    headers = {"X-Admin-Token": runtime.settings.admin_token}
    with TestClient(create_app(runtime=runtime), headers=headers) as client:
        report = client.get(f"/api/orders/{order_id}/insights").json()
        transfer = _by_id(report, "allow_transfer")
        assert transfer["patch"] == {"direct_only": None}

        # 采纳（结构化 patch + 自然语言 apply_text）→ 走 /orders/{id}/update → OrderService.update_order
        resp = client.post(
            f"/api/orders/{order_id}/update",
            json={"text": transfer["apply_text"], "patch": transfer["patch"]},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["changes"]["direct_only"] == ["true", None]
        assert "direct_only" not in body["order"]["conditions"]
        assert body["order"]["budget_max"] == 800  # 未点其他建议，不自动扩大预算

        receipts = client.get(f"/api/orders/{order_id}/receipts").json()["receipts"]
        updated = next(r for r in receipts if r["action"] == "updated")
        assert updated["detail"]["parse_mode"] == "insight"
        assert updated["detail"]["changes"]["direct_only"] == ["true", None]
        verified = client.get(f"/api/orders/{order_id}/receipts/verify").json()
        assert verified["valid"] is True and verified["checked_count"] == 1

        # 纯自然语言 apply_text 也可采纳（预算建议）
        report2 = client.get(f"/api/orders/{order_id}/insights").json()
        budget = _by_id(report2, "budget_up_5")
        resp2 = client.post(
            f"/api/orders/{order_id}/update", json={"text": budget["apply_text"]}
        )
        assert resp2.status_code == 200, resp2.text
        assert resp2.json()["order"]["budget_max"] == 840
        assert resp2.json()["changes"] == {"budget_max": [800, 840]}

        # 用户端结构化改单（patch-only，无自然语言）走同一 update_order，不经大模型
        resp3 = client.post(f"/api/orders/{order_id}/update", json={"patch": {"budget_max": 900}})
        assert resp3.status_code == 200, resp3.text
        assert resp3.json()["order"]["budget_max"] == 900
        receipts3 = client.get(f"/api/orders/{order_id}/receipts").json()["receipts"]
        latest_update = [r for r in receipts3 if r["action"] == "updated"][-1]
        assert latest_update["detail"]["parse_mode"] == "structured"

        # 校验 patch 入参边界
        assert (
            client.post(
                f"/api/orders/{order_id}/update", json={"patch": {"unknown_key": 1}}
            ).status_code
            == 422
        )
        assert client.post(f"/api/orders/{order_id}/update", json={}).status_code == 422


# ---------- 自动触发：24h 无命中 / 起飞前 1–2 天（WS insight），去重且不改单 ----------


class RecordingNotifier:
    def __init__(self) -> None:
        self.insights: list[tuple[int, dict]] = []

    def push_insight(self, order, report: dict) -> None:
        self.insights.append((order.id, report))


def test_tick_triggers_no_hit_24h_once_without_auto_update(session_factory):
    old_id = _order(
        session_factory,
        budget=800,
        created_at=NOW - timedelta(hours=25),
        conditions={"route": "福州-成都", "date": "2027-03-01"},
    )
    fresh_id = _order(
        session_factory,
        budget=800,
        created_at=NOW - timedelta(hours=2),
        conditions={"route": "福州-成都", "date": "2027-03-02"},
    )
    _offer(session_factory, date="2027-03-01", price=840, days_ago=1)
    notifier = RecordingNotifier()
    service = _service(session_factory, notifier, history_days=14)

    stats = service.tick()
    assert stats == {"triggered": 1, "no_hit_24h": 1, "pre_departure": 0}
    assert len(notifier.insights) == 1
    pushed_id, report = notifier.insights[0]
    assert pushed_id == old_id
    assert report["trigger"] == "no_hit_24h"
    assert report["disclaimer"] == DISCLAIMER
    assert any(s["dimension"] == "budget" for s in report["what_if"])
    assert fresh_id not in [item[0] for item in notifier.insights]

    # 重复 tick 不重复推送（持久化去重）
    assert service.tick() == {"triggered": 0, "no_hit_24h": 0, "pre_departure": 0}
    assert len(notifier.insights) == 1
    with session_factory() as session:
        reports = session.scalars(select(InsightReport)).all()
        assert len(reports) == 1
        assert reports[0].order_id == old_id
        assert reports[0].trigger == "no_hit_24h"
        # 只读估算：条件/预算不变，也没有 UPDATED 回执
        assert session.get(DelegationOrder, old_id).budget_max == 800
        assert session.scalars(select(Receipt)).all() == []


def test_tick_suppresses_no_hit_if_recent_match_within_24h(session_factory):
    order_id = _order(
        session_factory,
        created_at=NOW - timedelta(hours=40),
        conditions={"route": "福州-成都", "date": "2027-03-10"},
    )
    with session_factory.begin() as session:
        from app.enums import ReceiptAction as _RA
        from app.services.receipt_service import record_receipt

        record_receipt(session, order_id, _RA.MATCHED, {"event_id": "evt-recent"})
        receipt = session.scalars(select(Receipt)).one()
        receipt.created_at = NOW - timedelta(hours=1)
    notifier = RecordingNotifier()
    stats = _service(session_factory, notifier).tick()
    assert stats["no_hit_24h"] == 0
    assert notifier.insights == []


def test_tick_triggers_pre_departure_and_disabled_switch(session_factory):
    # 所有日期都相对 FakeClock 的 NOW 构造，避免真实日期漂移导致测试不稳定
    soon = (NOW.date() + timedelta(days=2)).isoformat()
    far = (NOW.date() + timedelta(days=5)).isoformat()
    soon_id = _order(
        session_factory,
        conditions={"route": "福州-成都", "date": soon},
        created_at=NOW,
    )
    far_id = _order(
        session_factory,
        conditions={"route": "福州-成都", "date": far},
        created_at=NOW,
    )
    _offer(session_factory, date=soon, price=700, days_ago=1)

    disabled_notifier = RecordingNotifier()
    disabled = _service(session_factory, disabled_notifier, enabled=False)
    assert disabled.tick() == {"triggered": 0, "no_hit_24h": 0, "pre_departure": 0}
    assert disabled_notifier.insights == []

    notifier = RecordingNotifier()
    service = _service(session_factory, notifier)
    stats = service.tick()
    assert stats == {"triggered": 1, "no_hit_24h": 0, "pre_departure": 1}
    assert [item[0] for item in notifier.insights] == [soon_id]
    assert notifier.insights[0][1]["trigger"] == "pre_departure"
    assert far_id not in [item[0] for item in notifier.insights]
    assert service.tick()["triggered"] == 0


def test_sweep_pushes_ws_insight_to_order_owner(runtime):
    from app.services.user_service import UserService

    service = UserService(runtime.session_factory)
    uid, secret = service.register()
    today_local = shanghai_now().date()
    tomorrow = (today_local + timedelta(days=1)).isoformat()
    admin_headers = {"X-Admin-Token": runtime.settings.admin_token}

    with TestClient(create_app(runtime=runtime), headers=admin_headers) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "auth", "user_id": uid, "user_secret": secret})
            assert ws.receive_json()["type"] == "hello"
            # 连接建立后再落单，确保不会在 WS 就绪前被启动时的首轮清扫抢先触发
            order_id = _order(
                runtime.session_factory,
                user_id=uid,
                budget=800,
                conditions={"route": "福州-成都", "date": tomorrow},
            )
            _offer(
                runtime.session_factory,
                date=tomorrow,
                price=840,
                days_ago=0,
                observed_at=now_utc(),
            )
            # 手动触发一轮清扫（与后台 30s 清扫走同一 after_sweep 钩子）
            sweep = client.post("/api/demo/sweep")
            assert sweep.status_code == 200
            msg = None
            for _ in range(6):
                incoming = ws.receive_json()
                if incoming.get("type") == "insight":
                    msg = incoming
                    break
            assert msg is not None, "未收到 insight 推送"
            assert msg["order_id"] == order_id
            assert msg["report"]["trigger"] == "pre_departure"
            assert msg["report"]["disclaimer"] == DISCLAIMER
            assert any(s["id"] == "budget_up_5" for s in msg["report"]["what_if"])


# ---------- 历史来源：真实巡检留档全部报价；种子预置演示数据 ----------


def test_real_flight_poller_persists_all_offer_snapshots_for_insights(session_factory, bus):
    MonitorEngine(session_factory, bus)
    order_id = _watching_order_id(
        session_factory,
        budget=1000,
        conditions={"route": "福州-成都", "date": "2027-02-14", "direct_only": "true"},
    )
    source = FakeFlyAISource(
        {
            ("福州", "成都", "2027-02-14"): [
                _flight("ZH9494", 960, seats=9, depart="18:50", airline="深航"),
                _flight("3U8001", 520, journey="中转", depart="20:00", airline="川航"),
                _flight("CA9001", 1200, seats=3, depart="21:00", airline="国航"),
                _flight("MU0001", 500, seats=0, depart="19:00", airline="东航"),
            ]
        }
    )
    poller = RealFlightPoller(session_factory, bus, source)
    assert poller.poll_once()["events"] == 1

    with session_factory() as session:
        offers = session.scalars(select(FlightOfferSnapshot)).all()
    assert {o.flight_no for o in offers} == {"ZH9494", "3U8001", "CA9001", "MU0001"}
    transfer_offer = next(o for o in offers if o.flight_no == "3U8001")
    assert transfer_offer.airline == "川航" and transfer_offer.journey_type == "中转"
    assert transfer_offer.price == 520 and transfer_offer.seats == 9

    # 洞察可直接消费真实巡检留下的报价明细（含被直飞/预算/余票拦下的航班）
    order = _order(
        session_factory,
        budget=1000,
        conditions={"route": "福州-成都", "date": "2027-02-14", "direct_only": "true"},
    )
    # 复用 poller 订单（同一目标/日期修改为 WATCHING 不必要，这里用新订单查询历史）
    report = WaitInsightService(session_factory).build_report(order)
    assert report["history"]["candidate_count"] == 4
    assert report["attribution"]["rules"]["direct"]["blocked_count"] == 1
    assert report["attribution"]["rules"]["budget"]["blocked_count"] == 1
    assert report["attribution"]["rules"]["seats"]["blocked_count"] == 1
    assert _by_id(report, "allow_transfer")["hits"] >= 1
    _ = order_id


def test_demo_seed_provides_insight_history_for_showcase_orders(client):
    seeded = client.post("/api/demo/seed").json()
    assert seeded["history_offers"] >= 10
    orders = client.get("/api/orders").json()["orders"]
    route_order = next(o for o in orders if o["target"] == "福州-成都")
    report = client.get(f"/api/orders/{route_order['id']}/insights").json()
    assert report["history"]["candidate_count"] == seeded["history_offers"]
    assert report["current"]["hits"] == 0
    assert _dimensions(report) >= {"budget", "date", "direct", "combo"}
    transfer = _by_id(report, "allow_transfer")
    assert transfer["applicable"] is True and transfer["hits"] >= 1
    assert _by_id(report, "budget_up_10")["patch"] == {"budget_max": 880}
    assert report["combos"]
    assert report["recommendations"]
    assert report["disclaimer"] == DISCLAIMER


def test_export_and_delete_cover_insight_reports(runtime):
    from app.services.user_service import UserService
    from app.services.audit_chain import AuditChainService

    service = UserService(runtime.session_factory)
    uid, secret = service.register()
    order_id = _order(
        runtime.session_factory,
        user_id=uid,
        budget=800,
        conditions={"route": "福州-成都", "date": "2027-02-14"},
    )
    _offer(runtime.session_factory, price=840, days_ago=0, observed_at=now_utc())
    report = runtime.wait_insight.build_report(order_id, trigger="manual", persist=True)
    assert report["report_id"] is not None

    exported = AuditChainService(runtime.session_factory).export_user(uid)
    assert len(exported["data"]["insight_reports"]) == 1
    assert exported["data"]["insight_reports"][0]["order_id"] == order_id
    assert exported["data"]["insight_reports"][0]["payload"]["disclaimer"] == DISCLAIMER

    deleted = AuditChainService(runtime.session_factory).delete_user_data(uid)
    assert deleted["deleted"]["insight_reports"] == 1
    with runtime.session_factory() as session:
        assert session.scalars(select(InsightReport)).all() == []
    _ = secret
