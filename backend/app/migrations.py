"""轻量版本化数据库迁移（零新依赖）。

- 新库/旧库统一由 ``init_db`` 先 ``Base.metadata.create_all`` 建齐当前模型表，再执行本模块迁移；
- ``schema_migrations`` 表记录已应用版本，每项迁移与版本记录在同一事务内，失败整体回滚；
- ``0001_baseline`` 为基线版本（表结构由 SQLAlchemy 模型维护），后续结构/数据变更按版本追加；
- 可通过 ``python -X utf8 -m app.migrate status|upgrade|check`` 查看/执行/校验迁移状态。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import Engine, inspect, text
from sqlalchemy.engine import Connection

BASELINE_VERSION = "0001_baseline"


@dataclass(frozen=True)
class Migration:
    version: str
    name: str
    # None 表示基线（表结构已由 Base.metadata.create_all 创建）
    apply: Callable[[Connection], None] | None = None


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=BASELINE_VERSION, name="baseline schema managed by SQLAlchemy models"),
)

LATEST_VERSION = max(m.version for m in MIGRATIONS)

_CREATE_MIGRATIONS_SQL = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version VARCHAR(64) PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    applied_at VARCHAR(40) NOT NULL
)
"""


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def ensure_migration_table(conn: Connection) -> None:
    conn.execute(text(_CREATE_MIGRATIONS_SQL))


def applied_versions(bind: Engine | Connection) -> list[str]:
    """返回已应用迁移版本（按版本升序）；迁移表不存在时返回空列表。"""
    try:
        if "schema_migrations" not in inspect(bind).get_table_names():
            return []
        sql = text("SELECT version FROM schema_migrations ORDER BY version ASC")
        if isinstance(bind, Engine):
            with bind.connect() as conn:
                rows = conn.execute(sql).scalars().all()
        else:
            rows = bind.execute(sql).scalars().all()
        return [str(version) for version in rows]
    except Exception:  # noqa: BLE001  # 尚未初始化的库视为无迁移记录
        return []


def current_schema_version(bind: Engine | Connection) -> str | None:
    versions = applied_versions(bind)
    return versions[-1] if versions else None


def pending_versions(
    bind: Engine | Connection, migrations: Iterable[Migration] = MIGRATIONS
) -> list[str]:
    applied = set(applied_versions(bind))
    return [m.version for m in sorted(migrations, key=lambda item: item.version) if m.version not in applied]


def run_migrations(
    engine: Engine, migrations: Iterable[Migration] = MIGRATIONS
) -> list[str]:
    """按版本顺序应用未执行迁移；返回本次新应用的版本列表。失败时该迁移回滚。"""
    ordered = sorted(migrations, key=lambda item: item.version)
    seen: set[str] = set()
    for migration in ordered:
        if migration.version in seen:
            raise ValueError(f"重复的迁移版本: {migration.version}")
        seen.add(migration.version)

    newly_applied: list[str] = []
    with engine.begin() as conn:
        ensure_migration_table(conn)
        already = {
            str(version)
            for version in conn.execute(text("SELECT version FROM schema_migrations")).scalars()
        }
        pending = [migration for migration in ordered if migration.version not in already]
        if pending and conn.dialect.name == "sqlite":
            # pysqlite 默认不会为 DDL 隐式开启事务：显式 BEGIN 让整批迁移可回滚，
            # 避免“迁移半途失败留下建了一半的表，但版本号未记录”的脏状态。
            raw = getattr(conn.connection, "dbapi_connection", None) or getattr(
                conn.connection, "connection", None
            )
            if raw is None or not getattr(raw, "in_transaction", False):
                conn.exec_driver_sql("BEGIN")
        for migration in pending:
            if migration.apply is not None:
                migration.apply(conn)
            conn.execute(
                text(
                    "INSERT INTO schema_migrations (version, name, applied_at) "
                    "VALUES (:version, :name, :applied_at)"
                ),
                {
                    "version": migration.version,
                    "name": migration.name,
                    "applied_at": _utc_now_iso(),
                },
            )
            newly_applied.append(migration.version)
    return newly_applied
