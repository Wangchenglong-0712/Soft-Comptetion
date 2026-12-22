"""通知可靠性：outbox 持久化重试、管理员可观测、飞书签名/加密/去重与主动推送。"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import time
from datetime import datetime, timedelta

import httpx
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.models import ChannelBinding, DecisionCard, NotificationDelivery
from app.runtime import build_runtime
from app.services.channel_bot import FeishuClient, decrypt_feishu_event
from app.services.feishu_notifier import FeishuAppNotifier
from app.services.outbox import OutboxService
from app.services.webhook import WebhookNotifier

from factories import make_order


def _sample():
    order = make_order(user_id="u_demo")
    order.id = 3
    card = DecisionCard(
        id=7,
        order_id=3,
        event_id=1,
        title="福州-成都：降价出现！",
        price=780,
        quantity=2,
        deadline_at=datetime(2027, 2, 14, 12, 45, 0),
        reasons=["来源是官方渠道"],
    )
    return order, card


def test_webhook_failure_enqueues_outbox_and_retry_succeeds(session_factory):
    now = [datetime(2026, 12, 22, 10, 0, 0)]
    outbox = OutboxService(
        session_factory,
        now_fn=lambda: now[0],
        base_backoff_seconds=10,
        default_max_attempts=3,
    )
    captured: list[httpx.Request] = []
    fail = [True]

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if fail[0]:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={"code": 0, "msg": "ok"})

    notifier = WebhookNotifier(
        "https://open.feishu.cn/open-apis/bot/v2/hook/secret-token",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
        outbox=outbox,
        retry_base_seconds=10,
        max_attempts=3,
    )
    order, card = _sample()
    assert notifier.notify(order, card) is False
    assert outbox.stats() == {"pending": 1, "sent": 0, "dead": 0, "total": 1}

    sender = {"webhook": notifier.send_raw}
    # 尚未到退避时间，不重试
    assert outbox.retry_due(sender)["checked"] == 0
    now[0] += timedelta(seconds=11)
    fail[0] = False
    stats = outbox.retry_due(sender)
    assert stats == {"checked": 1, "sent": 1, "failed": 0, "skipped": 0}
    assert outbox.stats() == {"pending": 0, "sent": 1, "dead": 0, "total": 1}
    # 重试发送的是已格式化的飞书协议体，而不是原始 payload
    body = json.loads(captured[-1].content.decode("utf-8"))
    assert set(body) == {"msg_type", "content"}
    assert "【望航】蹲到了" in body["content"]["text"]


def test_outbox_marks_dead_after_max_attempts_and_prunes(session_factory):
    now = [datetime(2026, 12, 22, 10, 0, 0)]
    outbox = OutboxService(
        session_factory,
        now_fn=lambda: now[0],
        base_backoff_seconds=5,
        default_max_attempts=2,
    )

    def always_fail(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="still down")

    notifier = WebhookNotifier(
        "https://hook.example/send",
        http=httpx.Client(transport=httpx.MockTransport(always_fail)),
        outbox=outbox,
        retry_base_seconds=5,
        max_attempts=2,
    )
    order, card = _sample()
    assert notifier.notify(order, card) is False
    now[0] += timedelta(seconds=6)
    stats = outbox.retry_due({"webhook": notifier.send_raw})
    assert stats["failed"] == 1
    assert outbox.stats()["dead"] == 1
    row = outbox.list_deliveries()[0]
    assert row["status"] == "dead" and row["attempts"] == 2 and row["last_error"]

    now[0] += timedelta(days=8)
    assert outbox.prune_sent(older_than_days=7) == 1
    assert outbox.stats()["total"] == 0


def test_admin_outbox_api_masks_secrets_and_requires_admin(runtime, client, user_client):
    runtime.outbox.enqueue(
        channel="webhook",
        target="https://open.feishu.cn/open-apis/bot/v2/hook/secret-token?key=topsecret",
        payload={"msg_type": "text", "content": {"text": "hi"}},
        kind="decision_card",
        error="timeout",
    )
    resp = client.get("/api/ops/outbox")
    assert resp.status_code == 200
    body = resp.json()
    assert body["stats"]["pending"] == 1
    row = body["deliveries"][0]
    assert "secret-token" not in row["target"] and "topsecret" not in row["target"]
    assert "***" in row["target"]
    # 非管理员不可见
    assert user_client.get("/api/ops/outbox").status_code == 401
    # 未到期不触发真实网络请求
    retry = client.post("/api/ops/outbox/retry")
    assert retry.status_code == 200
    assert retry.json()["stats"]["checked"] == 0


def test_feishu_client_send_text_and_app_notifier(session_factory):
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        if request.url.path.endswith("/auth/v3/tenant_access_token/internal"):
            return httpx.Response(200, json={"code": 0, "tenant_access_token": "t-123", "expire": 7200})
        if request.url.path.endswith("/im/v1/messages"):
            return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_sent"}})
        return httpx.Response(404, json={"code": 404})

    settings = Settings(
        database_url="sqlite://",
        feishu_app_id="cli_test",
        feishu_app_secret="sec_test",
        feishu_api_base_url="http://testserver",
    )
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://testserver")
    feishu = FeishuClient(settings, http)
    sent = feishu.send_text("ou_user_1", "你好")
    assert sent == {"sent": True, "message_id": "om_sent"}
    msg_req = captured[-1]
    assert msg_req.url.params["receive_id_type"] == "open_id"
    body = json.loads(msg_req.content)
    assert body["receive_id"] == "ou_user_1"
    assert body["msg_type"] == "text"
    assert json.loads(body["content"])["text"] == "你好"

    # 绑定用户后，FeishuAppNotifier 能主动推送交互卡片（带确认/拒绝按钮）；失败写入 outbox
    with session_factory.begin() as session:
        session.add(ChannelBinding(channel="feishu", external_id="ou_user_1", user_id="u_demo"))
    order, card = _sample()
    notifier = FeishuAppNotifier(session_factory, feishu)
    assert notifier.notify(order, card) is True
    last_body = json.loads(captured[-1].content)
    assert last_body["msg_type"] == "interactive"
    interactive = json.loads(last_body["content"])
    assert "【望航】蹲到了" in json.dumps(interactive, ensure_ascii=False)
    buttons = [
        button
        for element in interactive["elements"]
        if element.get("tag") == "action"
        for button in element.get("actions", [])
    ]
    assert {button["value"]["action"] for button in buttons} == {
        "card_confirm",
        "card_reject",
    }

    # 未绑定用户不发送
    order2 = make_order(user_id="u_nobody")
    order2.id = 9
    assert notifier.notify(order2, card) is False


def test_feishu_signature_encryption_and_duplicate_event():
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        feishu_verification_token="secret-token",
        feishu_encrypt_key="enc-key",
        feishu_event_max_age_seconds=300,
    )
    # 直接使用内存库夹具逻辑
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    from sqlalchemy.pool import StaticPool
    from app.db import init_db

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    init_db(engine)
    runtime = build_runtime(sessionmaker(bind=engine, expire_on_commit=False), settings=settings)
    payload = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "token": "secret-token", "event_id": "evt-1"},
        "event": {
            "sender": {"sender_id": {"open_id": "ou_enc"}},
            "message": {
                "message_id": "om_1",
                "message_type": "text",
                "content": json.dumps({"text": "帮助"}, ensure_ascii=False),
            },
        },
    }
    plain = json.dumps(payload, ensure_ascii=False)
    # AES-256-CBC 加密（与飞书 Encrypt Key 规则一致）
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

    key = hashlib.sha256(b"enc-key").digest()
    iv = os.urandom(16)
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plain.encode("utf-8")) + padder.finalize()
    encryptor = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    ciphertext = encryptor.update(padded) + encryptor.finalize()
    encrypted_b64 = base64.b64encode(iv + ciphertext).decode("ascii")
    assert decrypt_feishu_event("enc-key", encrypted_b64)["header"]["event_id"] == "evt-1"
    raw = json.dumps({"encrypt": encrypted_b64})
    ts = str(int(time.time()))
    nonce = "nonce-1"
    sig = hashlib.sha256(f"{ts}{nonce}enc-key{raw}".encode("utf-8")).hexdigest()

    with TestClient(create_app(runtime=runtime)) as client:
        headers = {
            "X-Lark-Request-Timestamp": ts,
            "X-Lark-Request-Nonce": nonce,
            "X-Lark-Signature": sig,
        }
        first = client.post(
            "/api/bots/feishu/events",
            content=raw.encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
        )
        assert first.status_code == 200, first.text
        assert first.json()["handled"] is True
        assert "绑定" in first.json()["reply"]
        # 同一 event_id 重放：去重不重复处理
        dup = client.post(
            "/api/bots/feishu/events",
            content=raw.encode("utf-8"),
            headers={**headers, "Content-Type": "application/json"},
        )
        assert dup.status_code == 200
        assert dup.json()["duplicate"] is True
        # 错误签名 → 403
        bad_sig = client.post(
            "/api/bots/feishu/events",
            content=raw.encode("utf-8"),
            headers={**headers, "X-Lark-Signature": "0" * 64, "Content-Type": "application/json"},
        )
        assert bad_sig.status_code == 403
        # 过期时间戳 → 403
        old_ts = str(int(time.time()) - 3600)
        old_sig = hashlib.sha256(f"{old_ts}{nonce}enc-key{raw}".encode("utf-8")).hexdigest()
        stale = client.post(
            "/api/bots/feishu/events",
            content=raw.encode("utf-8"),
            headers={
                "X-Lark-Request-Timestamp": old_ts,
                "X-Lark-Request-Nonce": nonce,
                "X-Lark-Signature": old_sig,
                "Content-Type": "application/json",
            },
        )
        assert stale.status_code == 403
    engine.dispose()
