"""用户身份服务：匿名注册、口令校验（只存摘要、常量时间比较）。"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from sqlalchemy.orm import sessionmaker

from app.models import User


class UserService:
    def __init__(self, session_factory: sessionmaker) -> None:
        self._session_factory = session_factory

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

    def verify(self, user_id: str | None, secret: str | None) -> bool:
        """校验用户口令；用户不存在或口令错误均返回 False。"""
        uid = (user_id or "").strip()
        if not uid or not secret:
            return False
        with self._session_factory() as session:
            user = session.get(User, uid)
            stored = user.secret_hash if user is not None else None
        if stored is None:
            return False
        return hmac.compare_digest(stored, self._hash(secret))
