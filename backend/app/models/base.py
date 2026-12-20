"""ORM 基类与共享工具。"""

from datetime import datetime, timezone
from enum import Enum

from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    """全局 Declarative 基类。"""


def now_utc() -> datetime:
    """库内统一存 naive UTC；展示层再转 Asia/Shanghai。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def str_enum(enum_cls: type[Enum]) -> SAEnum:
    """SQLite 下用 VARCHAR 存枚举 value（与 API JSON 一致），并生成 CHECK 约束。"""
    return SAEnum(
        enum_cls,
        native_enum=False,
        length=32,
        values_callable=lambda e: [m.value for m in e],
    )
