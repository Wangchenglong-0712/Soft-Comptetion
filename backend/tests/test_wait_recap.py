"""等待成绩单测试：守候时长/巡检轮次/决策卡确认率/支付与估算节省金额汇总及权限隔离（零网络）。"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.enums import (
    CardStatus,
    EventChannel,
    EventSource,
    EventType,
    OrderCategory,
    OrderStatus,
    ReceiptAction,
)
from app.models import (
    DecisionCard,
    DelegationOrder,
    FlightPriceSnapshot,
    MonitorEvent,
    OrderPollDiagnostic,
    Receipt,
)
from app.services.wait_recap import build_wait_recap

T0 = datetime(2026, 12, 20, 2, 0, 0)


def _seed_recap_orders(session_factory) -> dict:
    with session_factory.begin() as session:
        event = MonitorEvent(
            event_id="evt-recap-1",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={"route": "福州-成都", "date": "2027-02-14"},
        )
        session.add(event)
        session.flush()

        executed = DelegationOrder(
            user_id="u_recap",
            target="福州-成都机票",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=2,
            budget_max=1200,
            valid_until=T0 + timedelta(days=5),
            status=OrderStatus.EXECUTED,
            created_at=T0,
            updated_at=T0 + timedelta(hours=10),
        )
        watching = DelegationOrder(
            user_id="u_recap",
            target="福州-成都机票（在蹲）",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=900,
            valid_until=T0 + timedelta(days=5),
            status=OrderStatus.WATCHING,
            created_at=T0,
            updated_at=T0,
        )
        overpaid = DelegationOrder(
            user_id="u_recap",
            target="上海-北京机票（买贵）",
            category=OrderCategory.FLIGHT,
            conditions={"route": "上海-北京", "date": "2027-03-01"},
            quantity=1,
            budget_max=1500,
            valid_until=T0 + timedelta(days=5),
            status=OrderStatus.EXECUTED,
            created_at=T0,
            updated_at=T0 + timedelta(hours=2),
        )
        saved = DelegationOrder(
            user_id="u_recap",
            target="广州-深圳机票（省了）",
            category=OrderCategory.FLIGHT,
            conditions={"route": "广州-深圳", "date": "2027-03-02"},
            quantity=1,
            budget_max=800,
            valid_until=T0 + timedelta(days=5),
            status=OrderStatus.EXECUTED,
            created_at=T0,
            updated_at=T0 + timedelta(hours=1),
        )
        other_user = DelegationOrder(
            user_id="u_other",
            target="别人的委托",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            valid_until=T0 + timedelta(days=5),
            status=OrderStatus.WATCHING,
            created_at=T0,
            updated_at=T0,
        )
        session.add_all([executed, watching, overpaid, saved, other_user])
        session.flush()

        # 执行单：激活 → 3 张决策卡（确认/拒绝/过期）+ 2 轮巡检 + 1 次通知 + 实付 1560（锁价 1600）
        session.add_all(
            [
                Receipt(order_id=executed.id, action=ReceiptAction.ACTIVATED, detail={}, created_at=T0),
                Receipt(order_id=executed.id, action=ReceiptAction.NOTIFIED, detail={}, created_at=T0 + timedelta(hours=1)),
                Receipt(
                    order_id=executed.id,
                    action=ReceiptAction.PAYMENT_CONFIRMED,
                    detail={"quantity": 2, "total_price": 1600, "paid_amount": 1560, "price_changed": True},
                    created_at=T0 + timedelta(hours=10),
                ),
                Receipt(order_id=saved.id, action=ReceiptAction.ACTIVATED, detail={}, created_at=T0),
                Receipt(
                    order_id=saved.id,
                    action=ReceiptAction.PAYMENT_CONFIRMED,
                    detail={"quantity": 1, "total_price": 700, "paid_amount": None, "price_changed": False},
                    created_at=T0 + timedelta(hours=1),
                ),
                Receipt(order_id=overpaid.id, action=ReceiptAction.ACTIVATED, detail={}, created_at=T0),
                Receipt(
                    order_id=overpaid.id,
                    action=ReceiptAction.PAYMENT_CONFIRMED,
                    detail={"quantity": 1, "total_price": 1150, "paid_amount": 1150, "price_changed": False},
                    created_at=T0 + timedelta(hours=2),
                ),
            ]
        )
        for status in (CardStatus.CONFIRMED, CardStatus.REJECTED, CardStatus.EXPIRED):
            session.add(
                DecisionCard(
                    order_id=executed.id,
                    event_id=event.id,
                    title="决策卡",
                    price=800,
                    quantity=1,
                    deadline_at=T0 + timedelta(minutes=15),
                    status=status,
                    created_at=T0,
                )
            )
        session.add(
            DecisionCard(
                order_id=watching.id,
                event_id=event.id,
                title="待确认",
                price=800,
                quantity=1,
                deadline_at=T0 + timedelta(minutes=15),
                status=CardStatus.PENDING,
                created_at=T0,
            )
        )
        session.add_all(
            [
                OrderPollDiagnostic(order_id=executed.id, outcome="no_budget", created_at=T0 + timedelta(hours=1)),
                OrderPollDiagnostic(order_id=executed.id, outcome="hit", created_at=T0 + timedelta(hours=2)),
                OrderPollDiagnostic(order_id=watching.id, outcome="no_quotes", created_at=T0 + timedelta(hours=1)),
            ]
        )
        session.add_all(
            [
                # 激活前的旧快照不计入“首次观察价”
                FlightPriceSnapshot(route="福州-成都", date="2027-02-14", min_price=500, price_basis="final", checked_at=T0 - timedelta(hours=5)),
                FlightPriceSnapshot(route="福州-成都", date="2027-02-14", min_price=1000, price_basis="final", checked_at=T0 + timedelta(hours=1)),
                FlightPriceSnapshot(route="福州-成都", date="2027-02-14", min_price=800, price_basis="final", checked_at=T0 + timedelta(hours=3)),
                FlightPriceSnapshot(route="上海-北京", date="2027-03-01", min_price=1100, price_basis="final", checked_at=T0 + timedelta(hours=1)),
                FlightPriceSnapshot(route="广州-深圳", date="2027-03-02", min_price=800, price_basis="final", checked_at=T0 + timedelta(hours=1)),
            ]
        )
        return {
            "executed": executed.id,
            "watching": watching.id,
            "overpaid": overpaid.id,
            "saved": saved.id,
        }


def test_build_wait_recap_aggregates_durations_cards_payments_and_savings(session_factory):
    ids = _seed_recap_orders(session_factory)
    now = T0 + timedelta(hours=4)
    recap = build_wait_recap(session_factory, "u_recap", now=now, price_basis="final")
    summary = recap["summary"]
    assert summary["orders_total"] == 4
    assert summary["active_orders"] == 1
    assert summary["executed_orders"] == 3
    assert summary["paid_orders"] == 3
    assert summary["polls_total"] == 3
    assert summary["notified_total"] == 1
    assert summary["cards_total"] == 4
    assert summary["cards_confirmed"] == 1
    assert summary["cards_rejected"] == 1
    assert summary["cards_expired"] == 1
    assert summary["cards_pending"] == 1
    assert summary["confirm_rate"] == round(1 / 3, 4)
    # 实付：1560 + 700（未回填实付按锁价）+ 1150 = 3410
    assert summary["paid_total"] == 3410
    assert summary["reference_priced_orders"] == 4
    assert summary["saving_orders"] == 3
    # 执行单省 440；广州-深圳省 100；上海-北京多付 50 → 正节省 540 / 多付 50 / 净节省 490
    assert summary["saved_total"] == 540
    assert summary["overpaid_total"] == 50
    assert summary["net_saved_total"] == 490
    # 10h + 4h(在蹲) + 2h + 1h = 17h
    assert summary["wait_hours_total"] == 17.0

    by_id = {item["order_id"]: item for item in recap["orders"]}
    executed = by_id[ids["executed"]]
    assert executed["reference_price"] == 1000  # 激活前 500 的旧快照被忽略
    assert executed["reference_date"] == "2027-02-14"
    assert executed["saved_amount"] == 440
    assert executed["paid_quantity"] == 2
    assert executed["paid_total"] == 1560
    assert executed["locked_total"] == 1600
    assert executed["payment_count"] == 1
    assert executed["polls"] == 2
    assert executed["wait_hours"] == 10.0
    assert executed["cards"] == {
        "total": 3,
        "pending": 0,
        "confirmed": 1,
        "rejected": 1,
        "expired": 1,
    }
    assert executed["ended_at_local"] is not None

    watching = by_id[ids["watching"]]
    assert watching["status"] == "watching"
    assert watching["ended_at_local"] is None
    assert watching["wait_hours"] == 4.0
    assert watching["saved_amount"] is None
    assert watching["paid_total"] == 0

    by_id_saved = by_id[ids["saved"]]
    assert by_id_saved["saved_amount"] == 100
    assert by_id_saved["paid_total"] == 700
    by_id_overpaid = by_id[ids["overpaid"]]
    assert by_id_overpaid["saved_amount"] == -50

    assert recap["disclaimer"]
    assert recap["price_basis"] == "final"


def test_wait_recap_api_auth_isolation_and_delete(session_factory, runtime, client, user_client):
    _seed_recap_orders(session_factory)
    # 未认证不可访问
    assert user_client.get("/api/me/wait-recap").status_code == 401
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    # 新用户无委托：返回空汇总（不泄露他人数据）
    empty = user_client.get("/api/me/wait-recap", headers=headers)
    assert empty.status_code == 200, empty.text
    assert empty.json()["summary"]["orders_total"] == 0
    assert empty.json()["orders"] == []

    # 直接写入该用户的一条真实委托后可见
    with runtime.session_factory.begin() as session:
        session.add(
            DelegationOrder(
                user_id=reg["user_id"],
                target="福州-成都机票",
                category=OrderCategory.FLIGHT,
                conditions={"route": "福州-成都", "date": "2027-02-14"},
                quantity=1,
                valid_until=T0 + timedelta(days=5),
                status=OrderStatus.WATCHING,
                created_at=T0,
                updated_at=T0,
            )
        )
    mine = user_client.get("/api/me/wait-recap", headers=headers)
    assert mine.status_code == 200, mine.text
    body = mine.json()
    assert body["summary"]["orders_total"] == 1
    assert body["summary"]["active_orders"] == 1
    assert body["orders"][0]["target"] == "福州-成都机票"

    # 管理员可显式指定 user_id；不指定时 400
    assert client.get("/api/me/wait-recap").status_code == 400
    admin_view = client.get(f"/api/me/wait-recap?user_id={reg['user_id']}")
    assert admin_view.status_code == 200
    assert admin_view.json()["summary"]["orders_total"] == 1
    assert user_client.get("/api/me/wait-recap?user_id=u_recap", headers=headers).status_code == 403
