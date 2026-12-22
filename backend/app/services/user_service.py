"""用户身份服务：匿名注册、多设备令牌、一次性迁移码与口令校验（只存摘要、常量时间比较）。"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.orm import sessionmaker

from app.models import User, UserDeviceToken, UserTransferCode
from app.services.clock import now_utc

_TRANSFER_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"


class UserService:
    def __init__(self, session_factory: sessionmaker, *, now_fn=None) -> None:
        self._session_factory = session_factory
        self._now_fn = now_fn or now_utc

    @staticmethod
    def _hash(secret: str) -> str:
        return hashlib.sha256(secret.encode("utf-8")).hexdigest()

    def register(self) -> tuple[str, str]:
        """创建匿名用户，返回 (user_id, user_secret)；明文口令只返回这一次。"""
        user_id = f"u_{secrets.token_hex(6)}"
        secret = secrets.token_urlsafe(24)
        with self._session_factory.begin() as session:
            session.add(User(id=user_id, secret_hash=self._hash(secret)))
        return user_id, secret

    def register_demo(self) -> tuple[str, str]:
        """创建一次性演示沙箱身份（demo_ 前缀），其委托走 Mock 演示事件。"""
        user_id = f"demo_{secrets.token_hex(6)}"
        secret = secrets.token_urlsafe(24)
        with self._session_factory.begin() as session:
            session.add(User(id=user_id, secret_hash=self._hash(secret)))
        return user_id, secret

    def verify(self, user_id: str | None, secret: str | None) -> bool:
        """校验用户口令（首个设备凭证或已登记的设备令牌）；失败统一返回 False。"""
        uid = (user_id or "").strip()
        if not uid or not secret:
            return False
        digest = self._hash(secret)
        with self._session_factory() as session:
            user = session.get(User, uid)
            stored = user.secret_hash if user is not None else None
            if stored is not None and hmac.compare_digest(stored, digest):
                return True
            token = session.scalars(
                select(UserDeviceToken).where(
                    UserDeviceToken.user_id == uid,
                    UserDeviceToken.token_hash == digest,
                    UserDeviceToken.revoked_at.is_(None),
                )
            ).first()
            return token is not None

    def create_transfer_code(
        self, user_id: str, *, ttl_seconds: int = 600, channel_label: str = ""
    ) -> dict:
        """生成一次性设备迁移码（默认 10 分钟有效）。"""
        ttl = max(60, min(int(ttl_seconds), 3600))
        now = self._now_fn()
        with self._session_factory.begin() as session:
            if session.get(User, user_id) is None:
                raise LookupError(f"用户不存在: {user_id}")
            for _ in range(10):
                code = "".join(secrets.choice(_TRANSFER_ALPHABET) for _ in range(6))
                if session.get(UserTransferCode, code) is None:
                    break
            else:  # pragma: no cover
                raise RuntimeError("生成迁移码失败")
            session.add(
                UserTransferCode(
                    code=code,
                    user_id=user_id,
                    expires_at=now + timedelta(seconds=ttl),
                    used=False,
                    created_at=now,
                )
            )
        return {
            "code": code,
            "expires_in_seconds": ttl,
            "expires_at": (now + timedelta(seconds=ttl)).isoformat(),
            "instructions": f"在新设备用户端输入迁移码 {code}（{ttl // 60} 分钟内有效，仅可使用一次）",
        }

    def claim_transfer_code(self, code: str, *, label: str = "") -> tuple[str, str] | None:
        """新设备凭迁移码换取独立设备令牌；返回 (user_id, new_secret) 或 None。"""
        normalized = str(code or "").strip().upper()
        if not normalized:
            return None
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(UserTransferCode, normalized)
            if row is None or row.used or row.expires_at <= now:
                return None
            if session.get(User, row.user_id) is None:
                return None
            row.used = True
            new_secret = secrets.token_urlsafe(24)
            session.add(
                UserDeviceToken(
                    user_id=row.user_id,
                    token_hash=self._hash(new_secret),
                    label=str(label or "")[:64],
                    created_at=now,
                )
            )
            return row.user_id, new_secret

    def revoke_device_token(self, user_id: str, token_id: int) -> bool:
        """吊销某个设备令牌（不影响首个设备凭证与用户本身）。"""
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(UserDeviceToken, token_id)
            if row is None or row.user_id != user_id or row.revoked_at is not None:
                return False
            row.revoked_at = now
            return True

    def rotate_secret(self, user_id: str, *, revoke_device_tokens: bool = True) -> str:
        """重新生成主身份凭证（恢复码）：旧恢复码立即失效，默认同时吊销全部设备令牌。"""
        now = self._now_fn()
        new_secret = secrets.token_urlsafe(24)
        with self._session_factory.begin() as session:
            user = session.get(User, user_id)
            if user is None:
                raise LookupError(f"用户不存在: {user_id}")
            user.secret_hash = self._hash(new_secret)
            if revoke_device_tokens:
                session.execute(
                    update(UserDeviceToken)
                    .where(
                        UserDeviceToken.user_id == user_id,
                        UserDeviceToken.revoked_at.is_(None),
                    )
                    .values(revoked_at=now)
                    .execution_options(synchronize_session=False)
                )
        return new_secret
