"""匿名用户身份：首次打开用户端时注册，凭 (user_id, user_secret) 访问自己的数据。

只存口令的 SHA-256 摘要，不存明文；管理员凭 X-Admin-Token 可跨用户查看与操作。
"""

from datetime import datetime

from sqlalchemy import DateTime, String
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base, now_utc


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, comment="公开用户标识，如 u_ab12cd34ef56")
    secret_hash: Mapped[str] = mapped_column(String(64), comment="用户口令的 SHA-256 摘要（hex）")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now_utc)

    def __repr__(self) -> str:  # pragma: no cover
        return f"<User {self.id}>"
