"""支付结果可核验回执：订单号格式校验、实付金额一致性校验与链上回执输出。"""

from __future__ import annotations

import pytest

from app.engines.executor import ExecutionError
from app.models import DelegationOrder


def _awaiting_order(runtime) -> int:
    from test_payment_and_scoped_notifications import _confirm_real_payment_link

    return _confirm_real_payment_link(runtime.session_factory, runtime.executor, price=960)


LOCKED_TOTAL = 1920  # price=960 × quantity=2


def test_confirm_payment_validates_order_no_and_amount(runtime, client):
    order_id = _awaiting_order(runtime)
    bad_no = client.post(
        f"/api/orders/{order_id}/payment/confirm", json={"order_no": "bad no!"}
    )
    assert bad_no.status_code == 422

    mismatch = client.post(
        f"/api/orders/{order_id}/payment/confirm",
        json={"order_no": "FLIGGY20261222", "paid_amount": 900},
    )
    assert mismatch.status_code == 409
    assert "不一致" in mismatch.json()["detail"]

    # 失败请求不应改变待付款状态
    order = client.get(f"/api/orders/{order_id}").json()["order"]
    assert order["status"] == "awaiting_payment"

    ok = client.post(
        f"/api/orders/{order_id}/payment/confirm",
        json={"order_no": "FLIGGY20261222", "paid_amount": LOCKED_TOTAL},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["done"] is True
    receipt = body["payment_receipt"]
    assert receipt["action"] == "payment_confirmed"
    proof = receipt["proof"]
    assert proof["order_no"] == "FLIGGY20261222"
    assert proof["order_no_format_valid"] is True
    assert proof["amount_matches"] is True
    assert proof["verification"] == "order_no_and_amount"
    assert proof["locked_total"] == LOCKED_TOTAL
    assert receipt["receipt_id"] and receipt["chain_hash"]
    # 回执已写入链并通过校验
    verified = client.get(f"/api/orders/{order_id}/receipts/verify").json()
    assert verified["valid"] is True


def test_confirm_payment_without_proof_is_marked_unverified(runtime, client):
    order_id = _awaiting_order(runtime)
    res = client.post(f"/api/orders/{order_id}/payment/confirm", json={})
    assert res.status_code == 200
    proof = res.json()["payment_receipt"]["proof"]
    assert proof["verification"] == "unverified"
    assert proof["order_no"] is None and proof["amount_matches"] is None


def test_confirm_payment_format_only_verification(runtime, client):
    order_id = _awaiting_order(runtime)
    res = client.post(
        f"/api/orders/{order_id}/payment/confirm",
        json={"order_no": "ABC-12345"},
    )
    assert res.status_code == 200
    assert res.json()["payment_receipt"]["proof"]["verification"] == "order_no_format"


def test_confirm_payment_amount_only_verification(runtime, client):
    order_id = _awaiting_order(runtime)
    res2 = client.post(
        f"/api/orders/{order_id}/payment/confirm", json={"paid_amount": LOCKED_TOTAL}
    )
    assert res2.status_code == 200
    assert res2.json()["payment_receipt"]["proof"]["verification"] == "amount_only"


def test_executor_rejects_invalid_payment_reference_without_state_change(runtime):
    order_id = _awaiting_order(runtime)
    with pytest.raises(ExecutionError, match="订单号格式"):
        runtime.executor.confirm_payment(order_id, external_order_no="x")
    with runtime.session_factory() as session:
        order = session.get(DelegationOrder, order_id)
        assert order.status.value == "awaiting_payment"
