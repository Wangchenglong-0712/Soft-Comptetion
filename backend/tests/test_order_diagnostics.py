"""真实巡检未命中诊断（原因漏斗落库 + 查询接口 + 数据删除/保留期）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import select

from app.enums import OrderCategory, OrderStatus
from app.models import DelegationOrder, OrderPollDiagnostic
from app.services.order_diagnostics import build_order_diagnostics
from app.services.real_flight import RealFlightPoller
from app.services.retention import prune_old_data

from factories import make_order


class FakeSource:
    def __init__(self, flights):
        self._flights = flights

    def search_flights(self, origin, dest, date):
        if isinstance(self._flights, Exception):
            raise self._flights
        return [dict(item, date=date) for item in self._flights]


def _flight(flight_no="ZH9494", price=960, **overrides):
    base = {
        "flight_no": flight_no,
        "airline": "深航",
        "journey_type": "直达",
        "depart_time": "18:50",
        "date": "",
        "price": price,
        "seats": 9,
        "cabin_class": "经济舱",
        "duration_min": 185,
        "dep_airport": "福州长乐",
        "arr_airport": "成都天府",
        "booking_url": f"https://router.feizhu.com/{flight_no}",
    }
    base.update(overrides)
    return base


def _order(session_factory, *, user_id="u_diag", budget=1000, conditions=None):
    with session_factory.begin() as session:
        order = make_order(
            user_id=user_id,
            category=OrderCategory.FLIGHT,
            target="福州-成都",
            quantity=1,
            budget_max=budget,
            conditions=conditions or {"route": "福州-成都", "date": "2027-02-14"},
        )
        order.status = OrderStatus.WATCHING
        session.add(order)
        session.flush()
        return order.id


def test_poll_records_filtered_over_budget_candidate_and_source_failure(session_factory, bus):
    filtered_id = _order(
        session_factory,
        budget=1000,
        conditions={
            "route": "福州-成都",
            "date": "2027-02-14",
            "direct_only": "true",
            "min_checked_baggage_kg": "20",
        },
    )
    source = FakeSource(
        [
            _flight("MF1111", 700, journey_type="中转"),
            _flight("MF2222", 650, baggage_kg="10kg"),
        ]
    )
    poller = RealFlightPoller(session_factory, bus, source)
    poller.poll_once()
    report = build_order_diagnostics(session_factory, filtered_id)
    assert report["latest"]["outcome"] == "filtered"
    assert report["latest"]["total_quotes"] == 2
    assert report["latest"]["eligible"] == 0
    rejected = {item["reason"]: item["count"] for item in report["latest"]["rejected_labels"]}
    assert rejected == {"not_direct": 1, "baggage_insufficient": 1}
    assert "非直飞" in report["summary"]

    # 超出预算
    over_id = _order(session_factory, budget=500)
    poller = RealFlightPoller(session_factory, bus, FakeSource([_flight("ZH9494", 960)]))
    poller.poll_once()
    over_report = build_order_diagnostics(session_factory, over_id)
    assert over_report["latest"]["outcome"] == "over_budget"
    assert "超出当前预算" in over_report["summary"]

    # 命中候选
    hit_id = _order(session_factory, budget=1000)
    poller = RealFlightPoller(session_factory, bus, FakeSource([_flight("ZH9494", 960)]))
    poller.poll_once()
    hit_report = build_order_diagnostics(session_factory, hit_id)
    assert hit_report["latest"]["outcome"] == "candidate"
    assert hit_report["latest"]["total_quotes"] == 1

    # 数据源失败
    failed_id = _order(session_factory, budget=1000)
    poller = RealFlightPoller(session_factory, bus, FakeSource(RuntimeError("upstream down")))
    poller.poll_once()
    failed_report = build_order_diagnostics(session_factory, failed_id)
    assert failed_report["latest"]["outcome"] == "source_failed"
    assert "不可用" in failed_report["summary"]


def test_order_diagnostics_api_scoped_auth(runtime, user_client):
    owner = user_client.post("/api/users/register").json()
    other = user_client.post("/api/users/register").json()
    order_id = _order(runtime.session_factory, user_id=owner["user_id"])
    with runtime.session_factory.begin() as session:
        session.add(
            OrderPollDiagnostic(
                order_id=order_id,
                route="福州-成都",
                query_dates="2027-02-14",
                total_quotes=3,
                eligible=1,
                in_budget=0,
                outcome="over_budget",
                rejected={"not_direct": 2},
                created_at=datetime.utcnow(),
            )
        )
    headers = {"X-User-Id": owner["user_id"], "X-User-Secret": owner["user_secret"]}
    resp = user_client.get(
        f"/api/orders/{order_id}/diagnostics?limit=5", headers=headers
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["latest"]["outcome"] == "over_budget"
    assert body["rejected_totals"][0]["reason"] == "not_direct"
    assert "超出当前预算" in body["summary"]

    other_headers = {"X-User-Id": other["user_id"], "X-User-Secret": other["user_secret"]}
    assert (
        user_client.get(f"/api/orders/{order_id}/diagnostics", headers=other_headers).status_code
        == 404
    )
    assert user_client.get(f"/api/orders/{order_id}/diagnostics").status_code == 401


def test_diagnostics_pruned_by_retention_and_deleted_with_user(runtime):
    uid, secret = runtime.user_service.register()
    order_id = _order(runtime.session_factory, user_id=uid)
    old = datetime.utcnow() - timedelta(days=120)
    with runtime.session_factory.begin() as session:
        session.add(
            OrderPollDiagnostic(
                order_id=order_id,
                route="福州-成都",
                query_dates="2027-02-14",
                total_quotes=1,
                eligible=0,
                in_budget=0,
                outcome="filtered",
                rejected={"not_direct": 1},
                created_at=old,
            )
        )
        session.add(
            OrderPollDiagnostic(
                order_id=order_id,
                route="福州-成都",
                query_dates="2027-02-14",
                total_quotes=1,
                eligible=1,
                in_budget=1,
                outcome="candidate",
                rejected={},
                created_at=datetime.utcnow(),
            )
        )
    pruned = prune_old_data(runtime.session_factory, days=90)
    assert pruned["deleted"]["order_poll_diagnostics"] == 1
    with runtime.session_factory() as session:
        left = list(session.scalars(select(OrderPollDiagnostic)).all())
        assert len(left) == 1 and left[0].outcome == "candidate"

    exported = runtime.audit_chain.export_user(uid)
    assert len(exported["data"]["poll_diagnostics"]) == 1
    deleted = runtime.audit_chain.delete_user_data(uid)
    assert deleted["deleted"]["poll_diagnostics"] == 1
    with runtime.session_factory() as session:
        assert session.scalars(select(OrderPollDiagnostic)).all() == []
        assert session.get(DelegationOrder, order_id) is None
    assert secret  # 仅用于保留变量语义
