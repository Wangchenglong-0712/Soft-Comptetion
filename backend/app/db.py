"""数据库基础设施：SQLite + SQLAlchemy 2.x。

约定：库内时间统一存 naive UTC（见 models.base.now_utc），展示层再转本地时区。
"""

from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base


def build_engine(database_url: str) -> Engine:
    """创建引擎；SQLite 文件库自动创建父目录，测试可传内存库。"""
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        db_path = Path(database_url.removeprefix("sqlite:///"))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    return create_engine(database_url, connect_args=connect_args)


def init_db(engine: Engine) -> None:
    """建表。先导入 app.models 以确保全部模型注册进 Base.metadata。"""
    import app.models  # noqa: F401  # 注册模型

    Base.metadata.create_all(engine)


def make_session_factory(engine: Engine) -> sessionmaker:
    """会话工厂：expire_on_commit=False 方便提交后继续读取对象。"""
    return sessionmaker(bind=engine, expire_on_commit=False)
