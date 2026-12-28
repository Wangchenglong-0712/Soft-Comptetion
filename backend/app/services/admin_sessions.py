"""可吊销管理员会话与 TOTP 防重放服务。

会话令牌仍由 admin_auth 做 HMAC 签名与过期校验；本服务额外把 jti 持久化到
admin_sessions 表，退出登录时写 revoked_at 立即失效（不再等 12 小时自然过期）。
TOTP 防重放按密钥指纹记录已消费的最大时间步，同一动态码只能成功登录一次。
"""

from __future__ import annotations

import secrets
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models import AdminSession, AdminTotpCounter
from app.services.admin_auth import (
    create_admin_session_token,
    match_totp_counter,
    totp_secret_fingerprint,
    verify_admin_session_token,
)


def _utc_from_epoch(epoch: float) -> datetime:
    return datetime.fromtimestamp(float(epoch), tz=timezone.utc).replace(tzinfo=None)


class AdminSessionService:
    """管理员会话签发/校验/吊销与 TOTP 一次性消费。"""

    def __init__(self, session_factory: sessionmaker, *, now_epoch=None) -> None:
        self._session_factory = session_factory
        self._now_epoch = now_epoch or time.time

    def create(
        self,
        settings,
        *,
        actor: str = "admin",
        ttl_seconds: int = 12 * 3600,
    ) -> dict:
        """签发并持久化会话；返回 token/jti/expires_at（epoch 秒）。"""
        now_epoch = float(self._now_epoch())
        ttl = max(60, int(ttl_seconds))
        nonce = secrets.token_hex(8)
        token = create_admin_session_token(
            settings, ttl_seconds=ttl, now=now_epoch, nonce=nonce
        )
        issued_at = _utc_from_epoch(now_epoch)
        expires_epoch = int(now_epoch) + ttl
        with self._session_factory.begin() as session:
            session.add(
                AdminSession(
                    jti=nonce,
                    actor=str(actor or "admin")[:64],
                    created_at=issued_at,
                    expires_at=_utc_from_epoch(expires_epoch),
                    revoked_at=None,
                )
            )
        return {"token": token, "jti": nonce, "expires_at": expires_epoch}

    def verify(self, settings, token: str | None, *, now_epoch: float | None = None) -> str | None:
        """校验签名、过期、存在性与吊销状态；有效返回 actor，否则 None。"""
        raw = str(token or "").strip()
        current = float(self._now_epoch() if now_epoch is None else now_epoch)
        if not verify_admin_session_token(settings, raw, now=current):
            return None
        parts = raw.split(".")
        if len(parts) != 4 or parts[0] != "v1":
            return None
        with self._session_factory() as session:
            row = session.get(AdminSession, parts[2])
            if row is None or row.revoked_at is not None:
                return None
            if row.expires_at <= _utc_from_epoch(current):
                return None
            return row.actor

    def revoke(self, token: str | None, *, now_epoch: float | None = None) -> bool:
        """吊销会话令牌对应的会话；仅对格式正确的会话令牌生效。"""
        raw = str(token or "").strip()
        parts = raw.split(".")
        if len(parts) != 4 or parts[0] != "v1" or not parts[2]:
            return False
        current = float(self._now_epoch() if now_epoch is None else now_epoch)
        with self._session_factory.begin() as session:
            row = session.get(AdminSession, parts[2])
            if row is None or row.revoked_at is not None:
                return False
            row.revoked_at = _utc_from_epoch(current)
            return True

    def consume_totp(
        self,
        secret: str,
        code: str | None,
        *,
        window: int = 1,
        for_time: float | None = None,
    ) -> tuple[bool, str]:
        """校验并消费一个 TOTP 时间步；返回 (ok, reason)。reason: ok/invalid/replayed。"""
        counter = match_totp_counter(
            secret, code, window=window, for_time=for_time
        )
        if counter is None:
            return False, "invalid"
        fingerprint = totp_secret_fingerprint(secret)
        if not fingerprint:
            return False, "invalid"
        now_epoch = float(self._now_epoch() if for_time is None else for_time)
        try:
            with self._session_factory.begin() as session:
                row = session.get(AdminTotpCounter, fingerprint)
                if row is not None and counter <= int(row.last_counter):
                    return False, "replayed"
                if row is None:
                    session.add(
                        AdminTotpCounter(
                            fingerprint=fingerprint,
                            last_counter=counter,
                            updated_at=_utc_from_epoch(now_epoch),
                        )
                    )
                else:
                    row.last_counter = counter
                    row.updated_at = _utc_from_epoch(now_epoch)
        except IntegrityError:
            # 并发登录争用同一密钥：另一请求已写入更大/相同时间步，按重放拒绝
            return False, "replayed"
        return True, "ok"

    def purge_expired(self, *, older_than_days: int = 30, now_epoch: float | None = None) -> int:
        """清理过期/已吊销较久的管理员会话记录（供保留期治理调用）。"""
        from sqlalchemy import delete

        current = float(self._now_epoch() if now_epoch is None else now_epoch)
        cutoff = _utc_from_epoch(current) - timedelta(days=max(1, int(older_than_days)))
        with self._session_factory.begin() as session:
            result = session.execute(
                delete(AdminSession)
                .where(AdminSession.expires_at < cutoff)
                .execution_options(synchronize_session=False)
            )
            return int(result.rowcount or 0)


__all__ = ["AdminSessionService"]
