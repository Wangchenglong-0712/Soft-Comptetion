"""pytest 公共夹具：内存 SQLite + 会话工厂（测试零落盘）。"""

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import app.models  # noqa: F401  # 确保全部模型注册进 Base.metadata
from app.models.base import Base


@pytest.fixture()
def bus():
    """进程内事件总线（延迟导入，保持本文件在无 services 包时可用）。"""
    from app.services.event_bus import EventBus

    return EventBus()


@pytest.fixture()
def db_engine():
    """每测试一个全新内存库，互不污染。"""
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session_factory(db_engine):
    return sessionmaker(bind=db_engine, expire_on_commit=False)
