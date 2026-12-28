"""???????????????HMAC ??????????

? audit_chain.py ???AuditChainService ????????/??/?????
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.enums import ReceiptAction
from app.models import Receipt, ReceiptAuditChain, ReceiptAuditState

GENESIS = "GENESIS"

# 进程级 HMAC 密钥（由 runtime 启动时按配置设置；record_receipt 模块函数沿用该配置）
_HMAC_KEY: str | None = None
_HMAC_KEY_PREVIOUS: str | None = None


def configure_audit_hmac_key(key: str | None, previous: str | None = None) -> None:
    global _HMAC_KEY, _HMAC_KEY_PREVIOUS
    _HMAC_KEY = key or None
    _HMAC_KEY_PREVIOUS = previous or None


def get_audit_hmac_key() -> str | None:
    return _HMAC_KEY


def audit_hmac_key_id(key: str | None) -> str | None:
    """密钥标识（密钥摘要前 8 位，不泄露密钥本身），写入外部锚点便于轮换识别。"""
    if not key:
        return None
    return hashlib.sha256(str(key).encode("utf-8")).hexdigest()[:8]


def compute_receipt_signature(hash_hex: str, key: str | None = None) -> str | None:
    """HMAC-SHA256(key, hash)；未配置密钥时返回 None。"""
    effective = key if key is not None else _HMAC_KEY
    if not effective:
        return None
    return hmac.new(
        str(effective).encode("utf-8"), str(hash_hex).encode("utf-8"), hashlib.sha256
    ).hexdigest()


def canonical_json(value: Any) -> str:
    """规范化 JSON：键排序、紧凑分隔符、保留中文，保证跨进程可复现。"""
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


def _iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc).replace(tzinfo=None)
    return value.isoformat()


def _action_value(action: Any) -> str:
    return action.value if isinstance(action, ReceiptAction) else str(action)


def compute_receipt_hash(
    prev_hash: str,
    *,
    order_id: int | None,
    action: Any,
    detail: dict | None,
    created_at: datetime,
) -> str:
    """链式哈希：sha256(prev_hash + "|" + canonical_json({order_id, action, detail, created_at}))。"""
    payload = {
        "order_id": order_id,
        "action": _action_value(action),
        "detail": detail or {},
        "created_at": _iso(created_at),
    }
    material = f"{prev_hash}|{canonical_json(payload)}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _chain_key(order_id: int | None) -> str:
    return f"order:{order_id}" if order_id is not None else "global"


def _order_filter(column, order_id: int | None):
    return column.is_(None) if order_id is None else column == order_id


def _chain_rows(session: Session, order_id: int | None) -> list[ReceiptAuditChain]:
    return list(
        session.scalars(
            select(ReceiptAuditChain)
            .where(_order_filter(ReceiptAuditChain.order_id, order_id))
            .order_by(ReceiptAuditChain.id.asc())
        ).all()
    )


def _receipt_rows(session: Session, order_id: int | None) -> list[Receipt]:
    return list(
        session.scalars(
            select(Receipt)
            .where(_order_filter(Receipt.order_id, order_id))
            .order_by(Receipt.id.asc())
        ).all()
    )


def append_chain_for_receipt(
    session: Session, receipt: Receipt, *, hmac_key: str | None = None
) -> ReceiptAuditChain:
    """为一条已 flush（有 id）的回执追加链锚点并推进链头状态。幂等。"""
    existing = session.scalars(
        select(ReceiptAuditChain).where(ReceiptAuditChain.receipt_id == receipt.id)
    ).first()
    if existing is not None:
        return existing
    if receipt.created_at is None:
        receipt.created_at = now_utc()
    order_id = receipt.order_id
    latest = session.scalars(
        select(ReceiptAuditChain)
        .where(_order_filter(ReceiptAuditChain.order_id, order_id))
        .order_by(ReceiptAuditChain.id.desc())
        .limit(1)
    ).first()
    prev_hash = latest.hash if latest is not None else GENESIS
    digest = compute_receipt_hash(
        prev_hash,
        order_id=order_id,
        action=receipt.action,
        detail=receipt.detail or {},
        created_at=receipt.created_at,
    )
    row = ReceiptAuditChain(
        receipt_id=receipt.id,
        order_id=order_id,
        prev_hash=prev_hash,
        hash=digest,
        signature=compute_receipt_signature(digest, hmac_key),
        created_at=receipt.created_at,
    )
    session.add(row)
    key = _chain_key(order_id)
    state = session.get(ReceiptAuditState, key)
    if state is None:
        state = ReceiptAuditState(
            chain_key=key,
            receipt_count=0,
            head_hash=GENESIS,
            updated_at=receipt.created_at,
        )
        session.add(state)
    state.receipt_count = int(state.receipt_count or 0) + 1
    state.head_hash = digest
    state.updated_at = receipt.created_at
    session.flush()
    return row


def backfill_legacy_chain(
    session: Session, order_id: int | None, *, hmac_key: str | None = None
) -> int:
    """旧库兼容：仅当链完全没有锚点与状态时，为既有回执一次性补链。返回补链条数。"""
    if _chain_rows(session, order_id):
        return 0
    state = session.get(ReceiptAuditState, _chain_key(order_id))
    if state is not None and int(state.receipt_count or 0) > 0:
        return 0  # 链头状态存在但锚点全被删：这是篡改，绝不重新补链掩盖
    receipts = _receipt_rows(session, order_id)
    if not receipts:
        return 0
    for receipt in receipts:
        append_chain_for_receipt(session, receipt, hmac_key=hmac_key)
    return len(receipts)


def _fail(
    *,
    order_id: int | None,
    broken_at: int | None,
    broken_at_index: int | None,
    checked_count: int,
    reason: str,
    chain_head: str | None,
) -> dict:
    return {
        "order_id": order_id,
        "valid": False,
        "broken_at": broken_at,
        "broken_at_index": broken_at_index,
        "checked_count": checked_count,
        "reason": reason,
        "chain_head": chain_head,
    }


def _verify_in_session(
    session: Session,
    order_id: int | None,
    *,
    backfill: bool = True,
    hmac_key: str | None = None,
    hmac_key_previous: str | None = None,
) -> dict:
    effective_key = hmac_key if hmac_key is not None else _HMAC_KEY
    previous_key = hmac_key_previous if hmac_key_previous is not None else _HMAC_KEY_PREVIOUS
    if backfill:
        backfill_legacy_chain(session, order_id, hmac_key=effective_key)
    receipts = _receipt_rows(session, order_id)
    chains = _chain_rows(session, order_id)
    state = session.get(ReceiptAuditState, _chain_key(order_id))
    checked_count = len(receipts)
    chains_by_receipt = {chain.receipt_id: chain for chain in chains}

    prev_hash = GENESIS
    signed_backfilled = 0
    signatures_rotated = 0
    for index, receipt in enumerate(receipts):
        chain = chains_by_receipt.pop(receipt.id, None)
        if chain is None:
            return _fail(
                order_id=order_id,
                broken_at=receipt.id,
                broken_at_index=index,
                checked_count=checked_count,
                reason="missing_chain_entry",
                chain_head=prev_hash,
            )
        expected = compute_receipt_hash(
            prev_hash,
            order_id=receipt.order_id,
            action=receipt.action,
            detail=receipt.detail or {},
            created_at=receipt.created_at,
        )
        if chain.prev_hash != prev_hash or chain.hash != expected or chain.order_id != receipt.order_id:
            return _fail(
                order_id=order_id,
                broken_at=receipt.id,
                broken_at_index=index,
                checked_count=checked_count,
                reason="hash_mismatch",
                chain_head=prev_hash,
            )
        if effective_key:
            expected_sig = compute_receipt_signature(expected, effective_key)
            if chain.signature is None:
                # 兼容启用密钥前写入的旧链：哈希链本身校验通过后补签
                chain.signature = expected_sig
                signed_backfilled += 1
            elif hmac.compare_digest(str(chain.signature), str(expected_sig)):
                pass
            elif previous_key:
                # 密钥轮换过渡：旧密钥签名校验通过后用当前密钥重签
                previous_sig = compute_receipt_signature(expected, previous_key)
                if previous_sig and hmac.compare_digest(str(chain.signature), str(previous_sig)):
                    chain.signature = expected_sig
                    signatures_rotated += 1
                else:
                    return _fail(
                        order_id=order_id,
                        broken_at=receipt.id,
                        broken_at_index=index,
                        checked_count=checked_count,
                        reason="signature_mismatch",
                        chain_head=prev_hash,
                    )
            else:
                return _fail(
                    order_id=order_id,
                    broken_at=receipt.id,
                    broken_at_index=index,
                    checked_count=checked_count,
                    reason="signature_mismatch",
                    chain_head=prev_hash,
                )
        prev_hash = chain.hash

    if chains_by_receipt:
        # 锚点存在但对应回执缺失/被移到别的委托单：按锚点中的回执 id 定位
        extra = min(chains_by_receipt)
        return _fail(
            order_id=order_id,
            broken_at=extra,
            broken_at_index=len(receipts),
            checked_count=checked_count,
            reason="missing_receipt",
            chain_head=prev_hash,
        )

    if state is not None:
        if int(state.receipt_count or 0) != len(receipts) or state.head_hash != prev_hash:
            broken_at = receipts[-1].id if receipts else None
            return _fail(
                order_id=order_id,
                broken_at=broken_at,
                broken_at_index=len(receipts) - 1 if receipts else None,
                checked_count=checked_count,
                reason="state_mismatch",
                chain_head=prev_hash,
            )
    if signed_backfilled or signatures_rotated:
        session.flush()
    return {
        "order_id": order_id,
        "valid": True,
        "broken_at": None,
        "broken_at_index": None,
        "checked_count": checked_count,
        "reason": None,
        "chain_head": prev_hash if receipts else None,
        "signature_scheme": "hmac-sha256" if effective_key else "sha256",
        "signatures_backfilled": signed_backfilled,
        "signatures_rotated": signatures_rotated,
    }


def _dt(value: datetime | None) -> str | None:
    return _iso(value)


