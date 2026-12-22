"""Web Push（VAPID/加密/订阅/发送/清理）与用户数据主权相关测试。"""

from __future__ import annotations

import base64
import json
import os
from datetime import timedelta

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import Settings
from app.services.web_push import (
    WebPushNotifier,
    WebPushService,
    b64url_decode,
    b64url_encode,
    build_vapid_authorization,
    encrypt_web_push_payload,
    generate_vapid_keypair,
)


def _user_subscription_keys() -> tuple[ec.EllipticCurvePrivateKey, str, str]:
    private_key = ec.generate_private_key(ec.SECP256R1())
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    auth = b64url_encode(os.urandom(16))
    return private_key, b64url_encode(public_bytes), auth


def _decrypt_web_push(body: bytes, private_key: ec.EllipticCurvePrivateKey, auth: str) -> bytes:
    salt = body[:16]
    record_size = int.from_bytes(body[16:20], "big")
    assert record_size == 4096
    id_len = body[20]
    as_public = body[21 : 21 + id_len]
    ciphertext = body[21 + id_len :]
    user_public = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public)
    shared = private_key.exchange(ec.ECDH(), peer)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=b64url_decode(auth),
        info=b"WebPush: info\x00" + user_public + as_public,
    ).derive(shared)
    cek = HKDF(
        algorithm=hashes.SHA256(),
        length=16,
        salt=salt,
        info=b"Content-Encoding: aes128gcm\x00",
    ).derive(ikm)
    nonce = HKDF(
        algorithm=hashes.SHA256(),
        length=12,
        salt=salt,
        info=b"Content-Encoding: nonce\x00",
    ).derive(ikm)
    return AESGCM(cek).decrypt(nonce, ciphertext, None)


def test_vapid_keypair_and_authorization_jwt_signature():
    public_key, private_key = generate_vapid_keypair()
    assert len(b64url_decode(public_key)) == 65
    header = build_vapid_authorization(
        "https://fcm.googleapis.com/fcm/send/abc",
        public_key,
        private_key,
        subject="mailto:test@example.com",
        now=1_700_000_000,
    )
    assert header.startswith("vapid t=")
    token = header.split("t=", 1)[1].split(",", 1)[0]
    parts = token.split(".")
    assert len(parts) == 3
    claims = json.loads(b64url_decode(parts[1]))
    assert claims["aud"] == "https://fcm.googleapis.com"
    assert claims["sub"] == "mailto:test@example.com"
    assert claims["exp"] == 1_700_000_000 + 12 * 3600
    # 用公钥验证 ES256 签名（raw r||s 转 DER）
    raw_sig = b64url_decode(parts[2])
    r = int.from_bytes(raw_sig[:32], "big")
    s = int.from_bytes(raw_sig[32:], "big")
    pub = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), b64url_decode(public_key)
    )
    pub.verify(
        encode_dss_signature(r, s),
        (parts[0] + "." + parts[1]).encode("ascii"),
        ec.ECDSA(hashes.SHA256()),
    )
    with pytest.raises(ValueError):
        build_vapid_authorization("http://insecure.example/x", public_key, private_key, subject="mailto:a@b.c")


def test_encrypt_web_push_payload_roundtrip():
    private_key, p256dh, auth = _user_subscription_keys()
    payload = json.dumps({"title": "望航 · 决策卡", "body": "¥780"}, ensure_ascii=False).encode("utf-8")
    body = encrypt_web_push_payload(payload, p256dh, auth)
    plain = _decrypt_web_push(body, private_key, auth)
    assert plain == payload + b"\x02"
    with pytest.raises(ValueError):
        encrypt_web_push_payload(payload, "not-a-key", auth)
    with pytest.raises(ValueError):
        encrypt_web_push_payload(payload, p256dh, b64url_encode(b"short"))


def test_web_push_service_subscribe_send_and_cleanup(session_factory):
    requests: list[httpx.Request] = []
    statuses = [
        httpx.Response(201),
        httpx.Response(410),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return statuses.pop(0) if statuses else httpx.Response(201)

    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        web_push_vapid_subject="mailto:wingwatch@example.com",
        web_push_enabled=True,
    )
    service = WebPushService(
        session_factory,
        settings,
        http_client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    private_key, p256dh, auth = _user_subscription_keys()
    endpoint = "https://push.example.com/sub/abc"
    with pytest.raises(ValueError):
        service.subscribe("u_push", "http://insecure.example/x", p256dh, auth)
    with pytest.raises(ValueError):
        service.subscribe("u_push", endpoint, "bad", auth)
    result = service.subscribe("u_push", endpoint, p256dh, auth, user_agent="pytest")
    assert result["id"] and result["subscriptions"] == 1
    # 同 endpoint 重复订阅幂等更新
    again = service.subscribe("u_push", endpoint, p256dh, auth)
    assert again["id"] == result["id"]
    assert service.subscription_count("u_push") == 1
    public_key = service.public_key()
    assert public_key and len(b64url_decode(public_key)) == 65

    stats = service.send_to_user("u_push", {"title": "t", "body": "b"})
    assert stats["sent"] == 1
    req = requests[0]
    assert req.headers["content-encoding"] == "aes128gcm"
    assert req.headers["authorization"].startswith("vapid t=")
    assert req.headers["ttl"] == "3600"
    # 解密验证发送内容确实包含载荷
    body = req.content
    assert _decrypt_web_push(body, private_key, auth) == '{"title":"t","body":"b"}'.encode() + b"\x02"

    # 410 Gone：自动删除失效订阅
    stats2 = service.send_to_user("u_push", {"title": "again"})
    assert stats2["removed"] == 1
    assert service.subscription_count("u_push") == 0

    # 内存中仅存一份自动生成的 VAPID 密钥（跨实例持久化）
    other = WebPushService(session_factory, settings)
    assert other.public_key() == public_key


def test_web_push_notifier_sends_card_payload(session_factory):
    sent: list[tuple[str, dict]] = []

    class FakeService:
        def send_to_user(self, user_id: str, payload: dict) -> dict:
            sent.append((user_id, payload))
            return {"sent": 1, "failed": 0, "removed": 0, "subscriptions": 1}

    from types import SimpleNamespace

    notifier = WebPushNotifier(FakeService(), session_factory)
    order = SimpleNamespace(id=1, user_id="u_push_notify", target="福州-成都")
    card = SimpleNamespace(id=7, price=780, quantity=2, title="福州-成都 降价", source_note=None)
    notifier.notify(order, card)
    assert sent and sent[0][0] == "u_push_notify"
    assert sent[0][1]["data"]["type"] == "card"
    assert "¥780" in sent[0][1]["body"]
    sent.clear()
    notifier.notify_reminder(order, {"title": "出行提醒", "body": "带身份证"})
    assert sent[0][1]["data"]["type"] == "reminder"
    sent.clear()
    notifier.notify_payment_change(order, {"message": "价格变了"})
    assert sent[0][1]["data"]["type"] == "payment_change"


def test_web_push_api_subscribe_status_export_and_delete(user_client, runtime):
    reg = user_client.post("/api/users/register").json()
    creds = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    key_res = user_client.get("/api/me/push/public-key", headers=creds)
    assert key_res.status_code == 200
    assert key_res.json()["enabled"] is True
    assert len(b64url_decode(key_res.json()["public_key"])) == 65

    _private, p256dh, auth = _user_subscription_keys()
    endpoint = "https://push.example.com/sub/user-api"
    sub = user_client.post(
        "/api/me/push/subscribe",
        json={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        headers={**creds, "User-Agent": "pytest-agent"},
    )
    assert sub.status_code == 200, sub.text
    status = user_client.get("/api/me/push/status", headers=creds).json()
    assert len(status["subscriptions"]) == 1
    assert status["subscriptions"][0]["endpoint"] == endpoint

    # 导出包含 push_subscriptions；旋转恢复码后旧凭证失效
    exported = user_client.get("/api/me/export", headers=creds).json()
    assert exported["data"]["push_subscriptions"][0]["endpoint"] == endpoint
    rotated = user_client.post("/api/me/recovery-code/rotate", headers=creds)
    assert rotated.status_code == 200
    new_secret = rotated.json()["user_secret"]
    assert new_secret != reg["user_secret"]
    assert user_client.get("/api/users/me", headers=creds).status_code == 401
    new_creds = {"X-User-Id": reg["user_id"], "X-User-Secret": new_secret}
    assert user_client.get("/api/users/me", headers=new_creds).status_code == 200

    removed = user_client.post(
        "/api/me/push/unsubscribe", json={"endpoint": endpoint}, headers=new_creds
    )
    assert removed.json()["removed"] is True
    assert user_client.get("/api/me/push/status", headers=new_creds).json()["subscriptions"] == []

    # 删除账号密码：订阅随数据删除
    user_client.post(
        "/api/me/push/subscribe",
        json={"endpoint": endpoint, "keys": {"p256dh": p256dh, "auth": auth}},
        headers=new_creds,
    )
    deleted = user_client.request(
        "DELETE", "/api/me/data", json={"confirm": True}, headers=new_creds
    )
    assert deleted.status_code == 200
    assert deleted.json()["deleted"]["push_subscriptions"] == 1
    assert runtime.web_push.subscription_count(reg["user_id"]) == 0
