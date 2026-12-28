"""数据库基础设施：SQLite + SQLAlchemy 2.x。

约定：库内时间统一存 naive UTC（见 models.base.now_utc），展示层再转本地时区。
SQLite 连接调优：WAL 日志（巡检后台线程与 API 读写并发不互相阻塞）、
busy_timeout（写锁等待而非立刻报错）、synchronous=NORMAL（WAL 下安全且更快）。
"""

from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import sessionmaker

from app.models.base import Base


def build_engine(database_url: str) -> Engine:
    """创建引擎；SQLite 文件库自动创建父目录并设置并发 PRAGMA。"""
    is_sqlite = database_url.startswith("sqlite")
    is_file_sqlite = is_sqlite and ":memory:" not in database_url and database_url != "sqlite://"
    if database_url.startswith("sqlite:///") and ":memory:" not in database_url:
        db_path = Path(database_url.removeprefix("sqlite:///"))
        db_path.parent.mkdir(parents=True, exist_ok=True)
    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(database_url, connect_args=connect_args)

    if is_sqlite:

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection, _connection_record) -> None:  # pragma: no cover
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA busy_timeout=5000")
                cursor.execute("PRAGMA foreign_keys=ON")
                if is_file_sqlite:
                    cursor.execute("PRAGMA journal_mode=WAL")
                    cursor.execute("PRAGMA synchronous=NORMAL")
            finally:
                cursor.close()

    return engine


def init_db(engine: Engine) -> None:
    """建表并应用版本化迁移。先导入 app.models 以确保全部模型注册进 Base.metadata。"""
    import app.models  # noqa: F401  # 注册模型
    from app.migrations import run_migrations

    Base.metadata.create_all(engine)
    run_migrations(engine)


def make_session_factory(engine: Engine) -> sessionmaker:
    """会话工厂：expire_on_commit=False 方便提交后继续读取对象。"""
    return sessionmaker(bind=engine, expire_on_commit=False)
