"""管理员认证辅助：可选 TOTP 动态口令（RFC 6238，零依赖）与密钥生成工具。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time

from app.config import normalize_totp_secret

TOTP_PERIOD_SECONDS = 30
TOTP_DIGITS = 6


def generate_totp_secret() -> str:
    """生成 Base32 TOTP 密钥（160 bit）。"""
    return base64.b32encode(secrets.token_bytes(20)).decode("ascii").rstrip("=")


def totp_code(secret: str, *, for_time: float | None = None, period: int = TOTP_PERIOD_SECONDS) -> str:
    """按 RFC 6238（HMAC-SHA1、6 位）计算当前时间步动态码；非法密钥抛 ValueError。"""
    normalized = normalize_totp_secret(secret)
    if not normalized:
        raise ValueError("TOTP 密钥必须是合法 Base32")
    padding = "=" * (-len(normalized) % 8)
    key = base64.b32decode(normalized + padding, casefold=True)
    timestamp = time.time() if for_time is None else float(for_time)
    counter = int(timestamp // max(1, int(period)))
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    binary = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return str(binary % (10**TOTP_DIGITS)).zfill(TOTP_DIGITS)


def _session_signing_key(settings) -> bytes:
    material = (
        "admin-session|"
        + str(getattr(settings, "admin_token", ""))
        + "|"
        + str(getattr(settings, "admin_totp_secret", "") or "")
    )
    return material.encode("utf-8")


def create_admin_session_token(
    settings, *, ttl_seconds: int = 12 * 3600, now: float | None = None
) -> str:
    """签发短时管理员会话令牌（登录校验口令+TOTP 后使用；口令/TOTP 变更即全部失效）。"""
    issued_at = time.time() if now is None else float(now)
    expires_at = int(issued_at + max(60, int(ttl_seconds)))
    nonce = secrets.token_hex(8)
    message = f"v1.{expires_at}.{nonce}"
    signature = hmac.new(
        _session_signing_key(settings), message.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:40]
    return f"{message}.{signature}"


def verify_admin_session_token(
    settings, token: str | None, *, now: float | None = None
) -> bool:
    """校验管理员会话令牌（格式/签名/过期）。"""
    raw = str(token or "").strip()
    parts = raw.split(".")
    if len(parts) != 4 or parts[0] != "v1":
        return False
    _version, expires_raw, nonce, signature = parts
    if not expires_raw.isdigit() or not nonce or not signature:
        return False
    current = time.time() if now is None else float(now)
    if int(expires_raw) < int(current):
        return False
    message = f"v1.{expires_raw}.{nonce}"
    expected = hmac.new(
        _session_signing_key(settings), message.encode("utf-8"), hashlib.sha256
    ).hexdigest()[:40]
    return hmac.compare_digest(signature, expected)


def verify_totp(
    secret: str,
    code: str | None,
    *,
    window: int = 1,
    for_time: float | None = None,
    period: int = TOTP_PERIOD_SECONDS,
) -> bool:
    """校验 6 位 TOTP（允许 ±window 个时间步漂移）；缺失/格式错误返回 False。"""
    normalized_secret = normalize_totp_secret(secret)
    candidate = str(code or "").strip().replace(" ", "")
    if not normalized_secret or len(candidate) != TOTP_DIGITS or not candidate.isdigit():
        return False
    now = time.time() if for_time is None else float(for_time)
    for offset in range(-max(0, int(window)), max(0, int(window)) + 1):
        expected = totp_code(
            normalized_secret,
            for_time=now + offset * period,
            period=period,
        )
        if hmac.compare_digest(candidate, expected):
            return True
    return False


__all__ = [
    "TOTP_DIGITS",
    "TOTP_PERIOD_SECONDS",
    "create_admin_session_token",
    "generate_totp_secret",
    "totp_code",
    "verify_admin_session_token",
    "verify_totp",
]
