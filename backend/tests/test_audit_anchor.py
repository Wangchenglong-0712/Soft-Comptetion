"""审计链外部锚点、HMAC 密钥轮换与 CLI 工具测试。"""

from __future__ import annotations

import json
from datetime import datetime

from sqlalchemy import select

from app.config import Settings
from app.db import build_engine, init_db, make_session_factory
from app.enums import OrderCategory, ReceiptAction
from app.models import DelegationOrder, Receipt, ReceiptAuditChain, ReceiptAuditState
from app.services.audit_chain import AuditChainService, configure_audit_hmac_key
from app.services.receipt_service import record_receipt
from scripts import anchor_audit_chain


def _seed_order_with_receipts(session_factory) -> int:
    with session_factory.begin() as session:
        order = DelegationOrder(
            user_id="u_anchor",
            target="福州-成都",
            category=OrderCategory.FLIGHT,
            conditions={"route": "福州-成都", "date": "2027-02-14"},
            quantity=1,
            budget_max=1000,
            valid_until=datetime(2027, 2, 1),
        )
        session.add(order)
        session.flush()
        record_receipt(session, order.id, ReceiptAction.CREATED, {"input": "测试"})
        record_receipt(session, order.id, ReceiptAction.ACTIVATED, {})
        return order.id


def test_anchor_export_verify_detects_rollback_and_tamper(session_factory):
    service = AuditChainService(session_factory)
    order_id = _seed_order_with_receipts(session_factory)
    anchor = service.export_anchor()
    assert anchor["format"] == "wingwatch-audit-anchor-v1"
    assert len(anchor["entries"]) == 1
    assert anchor["entries"][0]["chain_key"] == f"order:{order_id}"
    assert anchor["entries"][0]["receipt_count"] == 2
    verified = service.verify_anchor(anchor)
    assert verified["valid"] is True and verified["head_matches"] is True

    # 锚点摘要被篡改
    tampered = json.loads(json.dumps(anchor))
    tampered["entries"][0]["head_hash"] = "0" * 64
    bad_digest = service.verify_anchor(tampered)
    assert bad_digest["valid"] is False
    assert bad_digest["digest_valid"] is False

    # 锚点之后合法追加回执：旧锚点仍应通过，并标出追加数量
    with session_factory.begin() as session:
        record_receipt(session, order_id, ReceiptAction.CANCELLED, {"reason": "test"})
    appended = service.verify_anchor(anchor)
    assert appended["valid"] is True
    assert appended["reason"] is None
    assert appended["head_matches"] is True
    assert appended["appended_chains"] == 1
    assert appended["appended_receipts"] == 1

    # 以追加后的最新锚点为基准，模拟整库回滚到最后一条回执之前：链计数减少必须拒绝
    latest_anchor = service.export_anchor()
    with session_factory.begin() as session:
        last_receipt = session.scalars(
            select(Receipt).where(Receipt.order_id == order_id).order_by(Receipt.id.desc()).limit(1)
        ).first()
        last_chain = session.scalars(
            select(ReceiptAuditChain)
            .where(ReceiptAuditChain.receipt_id == last_receipt.id)
            .limit(1)
        ).first()
        state = session.get(ReceiptAuditState, f"order:{order_id}")
        prev_chain = session.scalars(
            select(ReceiptAuditChain)
            .where(ReceiptAuditChain.order_id == order_id)
            .order_by(ReceiptAuditChain.id.desc())
            .offset(1)
            .limit(1)
        ).first()
        state.receipt_count = 2
        state.head_hash = prev_chain.hash
        session.delete(last_chain)
        session.delete(last_receipt)
    rolled = service.verify_anchor(latest_anchor)
    assert rolled["valid"] is False
    assert rolled["reason"] == "head_mismatch"
    assert rolled["mismatches"]


def test_hmac_anchor_requires_key_and_accepts_previous_key(session_factory):
    configure_audit_hmac_key("old-key")
    try:
        order_id = _seed_order_with_receipts(session_factory)
        old_service = AuditChainService(session_factory, hmac_key="old-key")
        anchor = old_service.export_anchor()
        assert anchor["signature"] and anchor["signature_key_id"]
        no_key = AuditChainService(session_factory).verify_anchor(anchor)
        assert no_key["valid"] is False and no_key["reason"] == "missing_hmac_key"
        # 新密钥 + 旧密钥过渡：锚点签名仍可校验
        rotated = AuditChainService(
            session_factory, hmac_key="new-key", hmac_key_previous="old-key"
        )
        assert rotated.verify_anchor(anchor)["valid"] is True
        assert rotated.verify_anchor(anchor)["signature_valid"] is True
        with session_factory() as session:
            first_chain = session.query(ReceiptAuditChain).filter_by(order_id=order_id).first()
            assert first_chain is not None
    finally:
        configure_audit_hmac_key(None)


def test_hmac_key_rotation_resigns_and_rejects_wrong_keys(session_factory):
    configure_audit_hmac_key("old-key")
    try:
        order_id = _seed_order_with_receipts(session_factory)
    finally:
        configure_audit_hmac_key(None)
    rotated = AuditChainService(
        session_factory, hmac_key="new-key", hmac_key_previous="old-key"
    )
    result = rotated.verify_order(order_id)
    assert result["valid"] is True
    assert result["signatures_rotated"] == 2
    # 再次校验已用新密钥，无需再轮换
    again = rotated.verify_order(order_id)
    assert again["signatures_rotated"] == 0
    # 仅用新密钥（不提供旧密钥）也能通过
    assert AuditChainService(session_factory, hmac_key="new-key").verify_all()["valid"]
    # 错误密钥 + 无旧密钥过渡 → 拒绝
    wrong = AuditChainService(session_factory, hmac_key="wrong-key").verify_order(order_id)
    assert wrong["valid"] is False and wrong["reason"] == "signature_mismatch"


def test_anchor_cli_export_and_verify(tmp_path, monkeypatch, capsys):
    db = tmp_path / "anchor.db"
    url = "sqlite:///" + db.as_posix()
    engine = build_engine(url)
    init_db(engine)
    session_factory = make_session_factory(engine)
    _seed_order_with_receipts(session_factory)
    engine.dispose()
    settings = Settings(
        database_url=url,
        background_sweeper_enabled=False,
        audit_chain_hmac_key="k1",
    )
    monkeypatch.setattr(anchor_audit_chain, "get_settings", lambda: settings)
    out = tmp_path / "anchor.json"
    assert anchor_audit_chain.main(["export", "--output", str(out)]) == 0
    assert out.exists()
    assert anchor_audit_chain.main(["verify", "--input", str(out)]) == 0
    # 修改锚点后 verify 返回 1
    data = json.loads(out.read_text(encoding="utf-8"))
    data["generated_at"] = "2000-01-01T00:00:00"
    out.write_text(json.dumps(data), encoding="utf-8")
    assert anchor_audit_chain.main(["verify", "--input", str(out)]) == 1
