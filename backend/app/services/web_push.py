"""Web Push（VAPID / RFC 8291 + RFC 8292）零新依赖实现。

能力：
- 标准 Web Push 加密（ECDH P-256 + HKDF-SHA256 + AES-128-GCM，aes128gcm 单记录）与 ES256 VAPID JWT；
- 订阅管理（每用户多设备 endpoint 唯一、失效 404/410 自动清理）；
- 消息发送失败只记日志/计数，不影响业务主链路；
- 未显式配置 VAPID 密钥时首次启动自动生成并持久化到 web_push_keys 表（适合自托管演示，
  生产建议改用环境变量 WEB_PUSH_VAPID_PUBLIC_KEY / WEB_PUSH_VAPID_PRIVATE_KEY 并妥善保管）；
- 仅发送用户主动订阅设备；删除用户数据/演示重置时同步清理订阅。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import time
from datetime import datetime
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.exceptions import InvalidSignature  # noqa: F401  # 保留给上层测试/扩展
from sqlalchemy import delete, select
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.models import WebPushKey, WebPushSubscription
from app.services.clock import now_utc

logger = logging.getLogger(__name__)

_RECORD_SIZE = 4096
_VAPID_JWT_TTL_SECONDS = 12 * 3600


def b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def b64url_decode(text: str) -> bytes:
    raw = str(text or "").strip()
    padding = "=" * (-len(raw) % 4)
    return base64.urlsafe_b64decode(raw + padding)


def generate_vapid_keypair() -> tuple[str, str]:
    """生成 P-256 VAPID 密钥对，返回 (public_key_b64url, private_key_b64url)。"""
    private_key = ec.generate_private_key(ec.SECP256R1())
    private_value = private_key.private_numbers().private_value
    private_bytes = private_value.to_bytes(32, "big")
    public_bytes = private_key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    return b64url_encode(public_bytes), b64url_encode(private_bytes)


def _load_private_key(private_b64: str) -> ec.EllipticCurvePrivateKey:
    raw = b64url_decode(private_b64)
    if len(raw) != 32:
        raise ValueError("VAPID 私钥必须是 32 字节 base64url 编码")
    return ec.derive_private_key(int.from_bytes(raw, "big"), ec.SECP256R1())


def _public_from_private(private_key: ec.EllipticCurvePrivateKey) -> str:
    return b64url_encode(
        private_key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        )
    )


def _der_to_raw_signature(der_signature: bytes) -> bytes:
    r, s = decode_dss_signature(der_signature)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _audience_for_endpoint(endpoint: str) -> str:
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("Web Push endpoint 必须是 https URL")
    return f"{parsed.scheme}://{parsed.netloc}"


def build_vapid_authorization(
    endpoint: str,
    public_key: str,
    private_key: str,
    *,
    subject: str,
    now: float | None = None,
) -> str:
    """构造 Authorization: vapid t=<ES256 JWT>, k=<public key>。"""
    audience = _audience_for_endpoint(endpoint)
    issued_at = int(time.time() if now is None else now)
    header = {"typ": "JWT", "alg": "ES256"}
    claims = {
        "aud": audience,
        "exp": issued_at + _VAPID_JWT_TTL_SECONDS,
        "sub": subject,
    }
    signing_input = (
        b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
        + "."
        + b64url_encode(json.dumps(claims, separators=(",", ":")).encode("utf-8"))
    )
    key = _load_private_key(private_key)
    der = key.sign(signing_input.encode("ascii"), ec.ECDSA(hashes.SHA256()))
    token = signing_input + "." + b64url_encode(_der_to_raw_signature(der))
    return f"vapid t={token}, k={public_key}"


def encrypt_web_push_payload(payload: bytes, p256dh: str, auth: str) -> bytes:
    """按 RFC 8291 aes128gcm 单记录加密推送内容；返回完整 request body。"""
    user_public_bytes = b64url_decode(p256dh)
    auth_secret = b64url_decode(auth)
    if len(user_public_bytes) != 65 or user_public_bytes[0] != 4:
        raise ValueError("p256dh 必须是未压缩 P-256 公钥（65 字节）")
    if len(auth_secret) != 16:
        raise ValueError("auth secret 必须是 16 字节")
    user_public_key = ec.EllipticCurvePublicKey.from_encoded_point(
        ec.SECP256R1(), user_public_bytes
    )
    ephemeral_private = ec.generate_private_key(ec.SECP256R1())
    as_public = ephemeral_private.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    shared_secret = ephemeral_private.exchange(ec.ECDH(), user_public_key)
    salt = os.urandom(16)
    ikm = HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=auth_secret,
        info=b"WebPush: info\x00" + user_public_bytes + as_public,
    ).derive(shared_secret)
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
    plaintext = payload + b"\x02"
    ciphertext = AESGCM(cek).encrypt(nonce, plaintext, None)
    record_header = salt + _RECORD_SIZE.to_bytes(4, "big") + bytes([len(as_public)]) + as_public
    return record_header + ciphertext


class WebPushService:
    def __init__(
        self,
        session_factory: sessionmaker,
        settings: Settings,
        *,
        http_client: httpx.Client | None = None,
        now_fn=None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._session_factory = session_factory
        self._settings = settings
        self._now_fn = now_fn or now_utc
        self._timeout = float(getattr(settings, "web_push_timeout_seconds", 5.0))
        self._http = http_client or httpx.Client(timeout=self._timeout, transport=transport)
        self._public_key: str | None = (settings.web_push_vapid_public_key or "").strip() or None
        self._private_key: str | None = (
            settings.web_push_vapid_private_key or ""
        ).strip() or None
        if self._public_key or self._private_key:
            if not (self._public_key and self._private_key):
                raise ValueError("WEB_PUSH_VAPID_PUBLIC_KEY 与 WEB_PUSH_VAPID_PRIVATE_KEY 必须同时配置")
            derived = _public_from_private(_load_private_key(self._private_key))
            if derived != self._public_key:
                raise ValueError("Web Push VAPID 公钥与私钥不匹配")

    @property
    def enabled(self) -> bool:
        return bool(self._settings.web_push_enabled)

    @property
    def subject(self) -> str:
        return str(self._settings.web_push_vapid_subject or "mailto:wingwatch@example.invalid")

    def ensure_keys(self) -> tuple[str, str]:
        """返回 (public, private)；未配置环境变量时从数据库读取或自动生成并持久化。"""
        if self._public_key and self._private_key:
            return self._public_key, self._private_key
        with self._session_factory.begin() as session:
            row = session.get(WebPushKey, 1)
            if row is None:
                public_key, private_key = generate_vapid_keypair()
                row = WebPushKey(id=1, public_key=public_key, private_key=private_key)
                session.add(row)
                session.flush()
            self._public_key = row.public_key
            self._private_key = row.private_key
        return self._public_key, self._private_key

    def public_key(self) -> str | None:
        if not self.enabled:
            return None
        return self.ensure_keys()[0]

    def subscription_count(self, user_id: str | None = None) -> int:
        with self._session_factory() as session:
            stmt = select(WebPushSubscription)
            if user_id:
                stmt = stmt.where(WebPushSubscription.user_id == user_id)
            return len(list(session.scalars(stmt).all()))

    def list_for_user(self, user_id: str) -> list[dict]:
        with self._session_factory() as session:
            rows = list(
                session.scalars(
                    select(WebPushSubscription)
                    .where(WebPushSubscription.user_id == user_id)
                    .order_by(WebPushSubscription.id.asc())
                ).all()
            )
        return [
            {
                "id": row.id,
                "endpoint": row.endpoint,
                "created_at": row.created_at.isoformat() if row.created_at else None,
                "last_success_at": row.last_success_at.isoformat() if row.last_success_at else None,
                "failure_count": int(row.failure_count or 0),
                "last_error": row.last_error,
            }
            for row in rows
        ]

    @staticmethod
    def _validate_subscription(endpoint: str, p256dh: str, auth: str) -> None:
        _audience_for_endpoint(endpoint)
        user_public_bytes = b64url_decode(p256dh)
        auth_secret = b64url_decode(auth)
        if len(user_public_bytes) != 65 or user_public_bytes[0] != 4:
            raise ValueError("p256dh 必须是未压缩 P-256 公钥（65 字节）")
        try:
            ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), user_public_bytes)
        except ValueError as exc:
            raise ValueError("p256dh 不是合法的 P-256 公钥") from exc
        if len(auth_secret) != 16:
            raise ValueError("auth secret 必须是 16 字节")

    def subscribe(
        self, user_id: str, endpoint: str, p256dh: str, auth: str, *, user_agent: str = ""
    ) -> dict:
        self._validate_subscription(endpoint, p256dh, auth)
        now = self._now_fn()
        with self._session_factory.begin() as session:
            existing = session.scalars(
                select(WebPushSubscription).where(WebPushSubscription.endpoint == endpoint)
            ).first()
            if existing is None:
                existing = WebPushSubscription(
                    user_id=user_id,
                    endpoint=endpoint,
                    p256dh=p256dh,
                    auth=auth,
                    user_agent=str(user_agent or "")[:256],
                    created_at=now,
                )
                session.add(existing)
            else:
                existing.user_id = user_id
                existing.p256dh = p256dh
                existing.auth = auth
                existing.user_agent = str(user_agent or "")[:256]
                existing.failure_count = 0
                existing.last_error = None
            session.flush()
            subscription_id = existing.id
            total = len(
                list(
                    session.scalars(
                        select(WebPushSubscription).where(
                            WebPushSubscription.user_id == user_id
                        )
                    ).all()
                )
            )
        return {"id": subscription_id, "subscriptions": total}

    def unsubscribe(self, user_id: str, endpoint: str) -> bool:
        with self._session_factory.begin() as session:
            result = session.execute(
                delete(WebPushSubscription)
                .where(
                    WebPushSubscription.user_id == user_id,
                    WebPushSubscription.endpoint == endpoint,
                )
                .execution_options(synchronize_session=False)
            )
            return bool(result.rowcount)

    def _mark_success(self, subscription_id: int) -> None:
        with self._session_factory.begin() as session:
            row = session.get(WebPushSubscription, subscription_id)
            if row is not None:
                row.last_success_at = self._now_fn()
                row.failure_count = 0
                row.last_error = None

    def _mark_failure(
        self, subscription_id: int, error: str, *, remove: bool = False
    ) -> None:
        with self._session_factory.begin() as session:
            row = session.get(WebPushSubscription, subscription_id)
            if row is None:
                return
            if remove:
                session.delete(row)
                return
            row.failure_count = int(row.failure_count or 0) + 1
            row.last_error = str(error)[:256]

    def _send_one(self, subscription: WebPushSubscription, payload: bytes) -> str:
        public_key, private_key = self.ensure_keys()
        endpoint = subscription.endpoint
        headers = {
            "TTL": str(int(self._settings.web_push_ttl_seconds)),
            "Content-Encoding": "aes128gcm",
            "Content-Type": "application/octet-stream",
            "Urgency": "high",
            "Authorization": build_vapid_authorization(
                endpoint,
                public_key,
                private_key,
                subject=self.subject,
            ),
        }
        body = encrypt_web_push_payload(payload, subscription.p256dh, subscription.auth)
        try:
            response = self._http.post(endpoint, content=body, headers=headers)
        except httpx.HTTPError as exc:
            self._mark_failure(subscription.id, f"network: {exc}")
            return "failed"
        if 200 <= response.status_code < 300:
            self._mark_success(subscription.id)
            return "sent"
        if response.status_code in (404, 410):
            self._mark_failure(subscription.id, f"http {response.status_code}", remove=True)
            return "removed"
        self._mark_failure(subscription.id, f"http {response.status_code}")
        return "failed"

    def send_to_user(self, user_id: str, payload: dict) -> dict:
        """向用户全部已订阅设备发送 JSON 载荷；返回发送统计。"""
        stats = {"sent": 0, "failed": 0, "removed": 0, "subscriptions": 0}
        if not user_id:
            return stats
        with self._session_factory() as session:
            subs = list(
                session.scalars(
                    select(WebPushSubscription).where(WebPushSubscription.user_id == user_id)
                ).all()
            )
            for sub in subs:
                session.expunge(sub)
        stats["subscriptions"] = len(subs)
        if not subs:
            return stats
        try:
            payload_bytes = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode(
                "utf-8"
            )
        except (TypeError, ValueError):
            logger.exception("Web Push 载荷序列化失败（忽略）")
            return stats
        for sub in subs:
            try:
                outcome = self._send_one(sub, payload_bytes)
            except Exception:  # noqa: BLE001  # 单设备失败不影响其余设备与主链路
                logger.exception("Web Push 发送异常（忽略）: subscription=%s", sub.id)
                outcome = "failed"
                self._mark_failure(sub.id, "encrypt/send error")
            stats[outcome] = stats.get(outcome, 0) + 1
        return stats


class WebPushNotifier:
    """把决策卡/提醒/待付款变化作为系统通知发送给已订阅 Web Push 的设备。"""

    is_in_app = False
    channel = "web_push"

    def __init__(self, service: WebPushService, session_factory: sessionmaker) -> None:
        self._service = service
        self._session_factory = session_factory

    def _recipients(self, order) -> list[str]:
        from app.services.share_recipients import order_recipient_ids

        return order_recipient_ids(self._session_factory, order)

    def _send(self, order, payload: dict) -> bool:
        sent = False
        for uid in self._recipients(order):
            stats = self._service.send_to_user(uid, payload)
            if int(stats.get("sent", 0) or 0) > 0:
                sent = True
        return sent

    def notify(self, order, card) -> bool:
        return self._send(
            order,
            {
                "title": f"望航 · {order.target} 出现了",
                "body": f"¥{card.price} / {card.quantity} 张 · {card.title}，打开确认是否购买",
                "tag": f"card-{card.id}",
                "data": {
                    "type": "card",
                    "url": f"/u?order={order.id}&card={card.id}",
                    "order_id": order.id,
                    "card_id": card.id,
                },
            },
        )

    def notify_blocked(self, order, event: dict, violations: list[str]) -> None:
        return None

    def notify_reminder(self, order, reminder: dict) -> bool:
        title = str(reminder.get("title") or f"望航 · {order.target} 出行提醒")
        body = str(reminder.get("body") or reminder.get("message") or order.target)
        return self._send(
            order,
            {
                "title": title,
                "body": body,
                "tag": f"reminder-{order.id}",
                "data": {"type": "reminder", "url": f"/u?order={order.id}", "order_id": order.id},
            },
        )

    def notify_payment_change(self, order, info: dict) -> bool:
        message = str(info.get("message") or "待付款报价/余票/官方链接有变化")
        return self._send(
            order,
            {
                "title": f"望航 · {order.target} 待付款提醒",
                "body": message,
                "tag": f"payment-{order.id}",
                "data": {"type": "payment_change", "url": f"/u?order={order.id}", "order_id": order.id},
            },
        )

    def notify_daily_brief(self, user_id: str, brief: dict) -> bool:
        summary = str(brief.get("summary") or "打开望航查看今日守候简报")
        stats = self._service.send_to_user(
            user_id,
            {
                "title": str(brief.get("headline") or "望航 · 今日守候简报")[:80],
                "body": summary[:160],
                "tag": f"daily-brief-{brief.get('brief_date') or 'today'}",
                "data": {"type": "daily_brief", "url": "/u"},
            },
        )
        return int(stats.get("sent", 0) or 0) > 0

    def send_test(self, user_id: str) -> tuple[bool, str | None]:
        """向该用户已订阅设备发送一条测试系统通知（不自动重试）。"""
        stats = self._service.send_to_user(
            user_id,
            {
                "title": "望航 · 通知通道测试",
                "body": "系统通知链路可用，点击查看。",
                "tag": "channel-test",
                "data": {"type": "channel_test", "url": "/u"},
            },
        )
        if stats.get("sent", 0) > 0:
            return True, None
        if not stats.get("subscriptions"):
            return False, "当前身份未订阅 Web Push 设备"
        return (
            False,
            "Web Push 投递失败（sent=%s failed=%s removed=%s）"
            % (stats.get("sent", 0), stats.get("failed", 0), stats.get("removed", 0)),
        )


__all__ = [
    "WebPushNotifier",
    "WebPushService",
    "b64url_decode",
    "b64url_encode",
    "build_vapid_authorization",
    "encrypt_web_push_payload",
    "generate_vapid_keypair",
]
