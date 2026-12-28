"""审计链与用户数据主权测试（W3 创新点 11，全内存 SQLite 零网络）。"""

from __future__ import annotations

import hashlib

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.enums import ReceiptAction
from app.main import create_app
from app.models import (
    DecisionCard,
    DelegationOrder,
    Receipt,
    ReceiptAuditChain,
    ReceiptAuditState,
    User,
)
from app.services.audit_chain import GENESIS, canonical_json, compute_receipt_hash

FLIGHT_TEXT = "帮我蹲2月14日MU5108福州到成都的晚班机票，预算800，两张，2月10日前有效"


def _create_flight_order(client, *, user_id: str = "u_demo", headers: dict | None = None) -> int:
    spec = client.post(
        "/api/orders/parse", json={"text": FLIGHT_TEXT}, headers=headers or {}
    ).json()["spec"]
    spec["user_id"] = user_id
    created = client.post("/api/orders", json=spec, headers=headers or {})
    assert created.status_code == 200, created.text
    order_id = created.json()["order"]["id"]
    activated = client.post(f"/api/orders/{order_id}/activate", headers=headers or {})
    assert activated.status_code == 200, activated.text
    return order_id


def _register(client) -> tuple[dict, dict]:
    reg = client.post("/api/users/register").json()
    creds = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    return reg, creds


# ---------- 链式哈希与校验 ----------


def test_chain_hash_formula_and_verify_valid(client, runtime):
    order_id = _create_flight_order(client)
    client.post(f"/api/orders/{order_id}/cancel")

    with runtime.session_factory() as session:
        receipts = session.scalars(
            select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id)
        ).all()
        chains = session.scalars(
            select(ReceiptAuditChain)
            .where(ReceiptAuditChain.order_id == order_id)
            .order_by(ReceiptAuditChain.id)
        ).all()
    assert len(receipts) == len(chains) == 3
    assert chains[0].prev_hash == GENESIS
    expected_first = compute_receipt_hash(
        GENESIS,
        order_id=order_id,
        action=receipts[0].action,
        detail=receipts[0].detail,
        created_at=receipts[0].created_at,
    )
    assert chains[0].hash == expected_first
    assert chains[1].prev_hash == chains[0].hash
    assert chains[2].prev_hash == chains[1].hash

    result = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert result["valid"] is True
    assert result["broken_at"] is None
    assert result["checked_count"] == 3
    assert result["chain_head"] == chains[-1].hash


def test_tampered_receipt_locates_broken_at(client, runtime):
    order_id = _create_flight_order(client)
    client.post(f"/api/orders/{order_id}/cancel")
    with runtime.session_factory() as session:
        receipts = session.scalars(
            select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id)
        ).all()
        target_id = receipts[1].id

    with runtime.session_factory.begin() as session:
        session.get(Receipt, target_id).detail = {"tampered": True}

    result = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert result["valid"] is False
    assert result["broken_at"] == target_id
    assert result["broken_at_index"] == 1
    assert result["reason"] == "hash_mismatch"
    assert result["checked_count"] == 3


def test_deleted_chain_row_or_full_chain_deletion_detected(client, runtime):
    order_id = _create_flight_order(client)
    with runtime.session_factory() as session:
        first_receipt_id = session.scalars(
            select(Receipt.id).where(Receipt.order_id == order_id).order_by(Receipt.id)
        ).first()

    # 删除单条链锚点
    with runtime.session_factory.begin() as session:
        chain = session.scalars(
            select(ReceiptAuditChain).where(ReceiptAuditChain.receipt_id == first_receipt_id)
        ).one()
        session.delete(chain)
    broken = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert broken["valid"] is False
    assert broken["broken_at"] == first_receipt_id
    assert broken["reason"] == "missing_chain_entry"

    # 删除整条链锚点（保留链头状态）也不能被重新补链掩盖
    with runtime.session_factory.begin() as session:
        for row in session.scalars(
            select(ReceiptAuditChain).where(ReceiptAuditChain.order_id == order_id)
        ).all():
            session.delete(row)
    broken_all = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert broken_all["valid"] is False
    assert broken_all["broken_at"] == first_receipt_id


def test_legacy_receipts_are_backfilled_once_then_verified(client, runtime):
    """模拟旧库：回执存在但完全没有审计链 → 首次校验一次性补链；之后可检测篡改。"""
    order_id = _create_flight_order(client)
    with runtime.session_factory.begin() as session:
        session.query(ReceiptAuditChain).filter(
            ReceiptAuditChain.order_id == order_id
        ).delete()
        state = session.get(ReceiptAuditState, f"order:{order_id}")
        if state is not None:
            session.delete(state)

    legacy = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert legacy["valid"] is True
    assert legacy["checked_count"] == 2

    with runtime.session_factory() as session:
        assert (
            len(
                session.scalars(
                    select(ReceiptAuditChain).where(ReceiptAuditChain.order_id == order_id)
                ).all()
            )
            == 2
        )

    with runtime.session_factory.begin() as session:
        receipt = session.scalars(
            select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id)
        ).first()
        receipt.detail = {"legacy_tampered": True}
        tampered_id = receipt.id
    after = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert after["valid"] is False
    assert after["broken_at"] == tampered_id


def test_verify_permissions_and_admin_verify_all(client, runtime):
    order_a = _create_flight_order(client, user_id="u_alice")
    order_b = _create_flight_order(client, user_id="u_bob")

    with TestClient(create_app(runtime=runtime)) as anon:
        assert anon.get(f"/api/orders/{order_a}/receipts/verify").status_code == 401
        assert anon.get("/api/receipts/verify").status_code == 401
        reg_a = anon.post("/api/users/register").json()
        creds_a = {"X-User-Id": reg_a["user_id"], "X-User-Secret": reg_a["user_secret"]}
        # 普通用户不是 u_alice：按 404 处理，不泄露存在性
        assert (
            anon.get(f"/api/orders/{order_a}/receipts/verify", headers=creds_a).status_code
            == 404
        )

    all_result = client.get("/api/receipts/verify").json()
    assert all_result["valid"] is True
    assert all_result["checked_count"] == 4
    assert {g["order_id"] for g in all_result["groups"]} == {order_a, order_b}

    with runtime.session_factory.begin() as session:
        receipt = session.scalars(
            select(Receipt).where(Receipt.order_id == order_b).order_by(Receipt.id)
        ).first()
        receipt.detail = {"tampered": "admin-check"}
        broken_id = receipt.id
    check = client.get("/api/receipts/verify").json()
    assert check["valid"] is False
    assert check["broken_order_id"] == order_b
    assert check["broken_at"] == broken_id


# ---------- 我的数据：导出 ----------


def test_export_my_data_scoped_and_digest_verifiable(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        reg_a, creds_a = _register(anon)
        reg_b, creds_b = _register(anon)
        order_a = _create_flight_order(anon, user_id=reg_a["user_id"], headers=creds_a)
        order_b = _create_flight_order(anon, user_id=reg_b["user_id"], headers=creds_b)

        assert anon.get("/api/me/export").status_code == 401
        assert (
            anon.get(f"/api/me/export?user_id={reg_b['user_id']}", headers=creds_a).status_code
            == 403
        )

        exported = anon.get("/api/me/export", headers=creds_a)
        assert exported.status_code == 200
        pkg = exported.json()
        assert pkg["format"] == "wingwatch-audit-export-v1"
        assert pkg["user_id"] == reg_a["user_id"]
        assert [o["id"] for o in pkg["data"]["orders"]] == [order_a]
        assert [r["order_id"] for r in pkg["data"]["receipts"]] == [order_a, order_a]
        assert order_b not in [o["id"] for o in pkg["data"]["orders"]]
        assert len(pkg["data"]["receipt_audit_chain"]) == 2
        assert pkg["verification"]["valid"] is True
        assert pkg["verification"]["checked_count"] == 2
        assert "secret" not in str(pkg["data"]["user"]).lower()

        body = {k: v for k, v in pkg.items() if k not in ("sha256", "digest_algorithm")}
        expected = hashlib.sha256(canonical_json(body).encode("utf-8")).hexdigest()
        assert pkg["digest_algorithm"] == "sha256"
        assert pkg["sha256"] == expected

    # 管理员可为指定用户导出
    with TestClient(
        create_app(runtime=runtime),
        headers={"X-Admin-Token": runtime.settings.admin_token},
    ) as admin:
        assert admin.get("/api/me/export").status_code == 400
        resp = admin.get(f"/api/me/export?user_id={reg_b['user_id']}")
        assert resp.status_code == 200
        assert resp.json()["user_id"] == reg_b["user_id"]


# ---------- 我的数据：删除 ----------


def test_delete_my_data_requires_confirm_and_leaves_anonymous_audit(runtime):
    with TestClient(create_app(runtime=runtime)) as anon:
        reg_a, creds_a = _register(anon)
        reg_b, creds_b = _register(anon)
        order_a = _create_flight_order(anon, user_id=reg_a["user_id"], headers=creds_a)
        order_b = _create_flight_order(anon, user_id=reg_b["user_id"], headers=creds_b)
        # 给用户 A 造一张决策卡，确认删除范围覆盖卡片
        with runtime.session_factory.begin() as session:
            event_id = session.scalars(select(DelegationOrder.id).where(DelegationOrder.id == order_a)).one()
            from app.enums import EventChannel, EventSource, EventType
            from app.models import MonitorEvent
            from datetime import timedelta
            from app.services.clock import now_utc

            event = MonitorEvent(
                event_id="evt-audit-delete",
                source=EventSource.FLIGHT,
                channel=EventChannel.OFFICIAL,
                type=EventType.PRICE_DROP,
                payload={"flight_no": "MU5108", "price": 500, "seats": 2},
            )
            session.add(event)
            session.flush()
            session.add(
                DecisionCard(
                    order_id=event_id,
                    event_id=event.id,
                    title="测试卡",
                    price=500,
                    quantity=1,
                    deadline_at=now_utc() + timedelta(minutes=10),
                )
            )

        # 未确认 → 400，数据保持不变
        refused = anon.request("DELETE", "/api/me/data", headers=creds_a, json={})
        assert refused.status_code == 400
        assert "confirm" in refused.json()["detail"]
        assert anon.get(f"/api/orders/{order_a}", headers=creds_a).status_code == 200

        # 二次确认 → 清理
        deleted = anon.request(
            "DELETE", "/api/me/data", headers=creds_a, json={"confirm": True}
        )
        assert deleted.status_code == 200
        payload = deleted.json()
        assert payload["status"] == "deleted"
        assert payload["deleted"]["orders"] == 1
        assert payload["deleted"]["receipts"] == 2
        assert payload["deleted"]["cards"] == 1
        audit_receipt_id = payload["audit_receipt_id"]
        assert reg_a["user_id"] not in str(payload)

        # 旧身份已注销、业务数据清空
        assert anon.get(f"/api/orders?user_id={reg_a['user_id']}", headers=creds_a).status_code == 401

    with runtime.session_factory() as session:
        assert session.get(DelegationOrder, order_a) is None
        assert session.get(DelegationOrder, order_b) is not None
        assert session.scalars(select(Receipt).where(Receipt.order_id == order_a)).all() == []
        assert (
            session.scalars(
                select(ReceiptAuditChain).where(ReceiptAuditChain.order_id == order_a)
            ).all()
            == []
        )
        assert session.get(ReceiptAuditState, f"order:{order_a}") is None
        assert session.get(User, reg_a["user_id"]) is None
        audit = session.get(Receipt, audit_receipt_id)
        assert audit is not None
        assert audit.order_id is None
        assert audit.action is ReceiptAction.DATA_DELETED
        assert audit.detail["deleted"]["orders"] == 1
        assert reg_a["user_id"] not in canonical_json(audit.detail)
        # 另一用户数据不受影响
        assert len(session.scalars(select(Receipt).where(Receipt.order_id == order_b)).all()) == 2
        # 删除审计回执自身也入链
        chain = session.scalars(
            select(ReceiptAuditChain).where(ReceiptAuditChain.receipt_id == audit_receipt_id)
        ).one()
        assert chain.order_id is None
        assert chain.prev_hash == GENESIS

    # 管理员一键核验：剩余数据与匿名清理链均完整
    with TestClient(
        create_app(runtime=runtime),
        headers={"X-Admin-Token": runtime.settings.admin_token},
    ) as admin:
        verified = admin.get("/api/receipts/verify").json()
        assert verified["valid"] is True
        assert verified["checked_count"] == 3  # 用户 B 的 2 条 + 匿名清理审计 1 条


# ---------- 可选 HMAC 签名（防数据库整体重写伪造） ----------


def test_audit_chain_hmac_signature_detects_forged_chain(session_factory):
    from app.config import Settings
    from app.runtime import build_runtime

    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        audit_chain_hmac_key="super-secret-hmac-key",
    )
    runtime = build_runtime(session_factory, settings=settings)
    with TestClient(
        create_app(runtime=runtime), headers={"X-Admin-Token": settings.admin_token}
    ) as client:
        order_id = _create_flight_order(client)
        result = client.get(f"/api/orders/{order_id}/receipts/verify").json()
        assert result["valid"] is True
        assert result["signature_scheme"] == "hmac-sha256"

        with runtime.session_factory() as session:
            chain = session.scalars(
                select(ReceiptAuditChain)
                .where(ReceiptAuditChain.order_id == order_id)
                .order_by(ReceiptAuditChain.id)
            ).first()
            assert chain.signature and len(chain.signature) == 64
            chain_id = chain.id

        # 模拟旧数据：去掉签名后校验会按当前密钥补签（兼容启用密钥前的链）
        with runtime.session_factory.begin() as session:
            session.get(ReceiptAuditChain, chain_id).signature = None
        backfilled = client.get(f"/api/orders/{order_id}/receipts/verify").json()
        assert backfilled["valid"] is True
        assert backfilled["signatures_backfilled"] == 1

        # 攻击者改回执并重算整条 hash 链，但没有 HMAC 密钥 → 签名不匹配
        with runtime.session_factory.begin() as session:
            receipts = session.scalars(
                select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id)
            ).all()
            receipts[0].detail = {"forged": True}
            receipt_by_id = {item.id: item for item in receipts}
            chains = session.scalars(
                select(ReceiptAuditChain)
                .where(ReceiptAuditChain.order_id == order_id)
                .order_by(ReceiptAuditChain.id)
            ).all()
            prev = GENESIS
            for row in chains:
                item = receipt_by_id[row.receipt_id]
                row.prev_hash = prev
                row.hash = compute_receipt_hash(
                    prev,
                    order_id=item.order_id,
                    action=item.action,
                    detail=item.detail,
                    created_at=item.created_at,
                )
                prev = row.hash
                # 攻击者保留旧签名（无法用密钥重算）
            state = session.get(ReceiptAuditState, f"order:{order_id}")
            state.head_hash = prev
        forged = client.get(f"/api/orders/{order_id}/receipts/verify").json()
        assert forged["valid"] is False
        assert forged["reason"] == "signature_mismatch"
