"""pytest 公共夹具：内存 SQLite + 会话工厂 + 应用运行时（测试零落盘、零网络）。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import init_db
from app.main import create_app
from app.runtime import build_runtime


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
    init_db(engine)
    yield engine
    engine.dispose()


@pytest.fixture()
def session_factory(db_engine):
    return sessionmaker(bind=db_engine, expire_on_commit=False)


@pytest.fixture()
def runtime(session_factory):
    """测试运行时：内存库 + 不接 LLM/天气/真实盯票（零网络，解析走规则兜底）。"""
    return build_runtime(
        session_factory,
        settings=Settings(
            database_url="sqlite://",
            deepseek_api_key=None,
            ai_vision_api_key=None,
            gaode_api_key=None,
            real_flight_enabled=False,
            background_sweeper_enabled=False,
            # 测试默认关闭公开外部数据源，保证零网络、确定性
            public_data_enabled=False,
            # 测试与本地 .env 的免打扰时段解耦，避免夜间运行时事件被暂存导致用例不稳定
            quiet_hours_start=None,
            quiet_hours_end=None,
        ),
    )


@pytest.fixture()
def client(runtime):
    """触发 lifespan 的 TestClient（默认带管理员口令头：管理端视角用例）。"""
    app = create_app(runtime=runtime)
    with TestClient(
        app, headers={"X-Admin-Token": runtime.settings.admin_token}
    ) as test_client:
        yield test_client


@pytest.fixture()
def user_client(runtime):
    """不带管理员口令头的 TestClient（普通用户凭证视角用例）。"""
    app = create_app(runtime=runtime)
    with TestClient(app) as test_client:
        yield test_client
