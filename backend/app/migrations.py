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


def _table_columns(conn: Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}


def _add_column_if_missing(conn: Connection, table: str, column: str, ddl: str) -> bool:
    """幂等加列：新库由模型 create_all 已建出该列时跳过；旧库补列。"""
    if column in _table_columns(conn, table):
        return False
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))
    return True


def _migrate_fare_breakdown_and_price_basis(conn: Connection) -> None:
    """0002：真实航班含税明细 + 快照价格口径。

    - decision_cards 增加 ticket_price / airport_fee / fuel_surcharge（可空）；
    - flight_price_snapshots / flight_offer_snapshots 增加 price_basis：
      历史行是票面价口径 → 默认值 'ticket' 标记；新写入由 ORM 显式给 'final'（含税估算）或 'ticket'。
    """
    _add_column_if_missing(conn, "decision_cards", "ticket_price", "ticket_price INTEGER")
    _add_column_if_missing(conn, "decision_cards", "airport_fee", "airport_fee INTEGER")
    _add_column_if_missing(conn, "decision_cards", "fuel_surcharge", "fuel_surcharge INTEGER")
    _add_column_if_missing(
        conn,
        "flight_price_snapshots",
        "price_basis",
        "price_basis VARCHAR(16) NOT NULL DEFAULT 'ticket'",
    )
    _add_column_if_missing(
        conn,
        "flight_offer_snapshots",
        "price_basis",
        "price_basis VARCHAR(16) NOT NULL DEFAULT 'ticket'",
    )


def _migrate_audit_chain_hmac_signature(conn: Connection) -> None:
    """0003：审计链锚点增加可选 HMAC 签名列（旧数据为空，校验时按配置补签）。"""
    _add_column_if_missing(conn, "receipt_audit_chain", "signature", "signature VARCHAR(64)")


def _migrate_roundtrip_payment_and_notify_tracking(conn: Connection) -> None:
    """0004：往返分程进度、待付款超时、防重价上下文列（旧库补列，新库跳过）。"""
    _add_column_if_missing(conn, "delegation_orders", "leg_progress", "leg_progress JSON")
    _add_column_if_missing(conn, "delegation_orders", "payment_leg", "payment_leg VARCHAR(8)")
    _add_column_if_missing(
        conn, "delegation_orders", "payment_deadline_at", "payment_deadline_at DATETIME"
    )
    _add_column_if_missing(
        conn, "delegation_orders", "last_notified_at", "last_notified_at DATETIME"
    )
    _add_column_if_missing(
        conn, "delegation_orders", "last_notified_date", "last_notified_date VARCHAR(16)"
    )
    _add_column_if_missing(
        conn, "delegation_orders", "last_notified_flight", "last_notified_flight VARCHAR(16)"
    )


def _migrate_decision_card_fare_policy(conn: Connection) -> None:
    """0010：决策卡增加退改签估算 JSON（票价档位/阶梯手续费/改签成本，旧数据为空）。"""
    _add_column_if_missing(conn, "decision_cards", "fare_policy", "fare_policy JSON")


def _migrate_decision_card_tax_column(conn: Connection) -> None:
    """0009：决策卡增加国际/港澳台航线境外税费估算列（旧数据为空）。"""
    _add_column_if_missing(conn, "decision_cards", "tax", "tax INTEGER")


def _migrate_decision_card_passenger_breakdown(conn: Connection) -> None:
    """0008：决策卡增加乘客构成/整单总价明细列（旧数据为空）。"""
    _add_column_if_missing(
        conn, "decision_cards", "passenger_breakdown", "passenger_breakdown JSON"
    )


def _migrate_offer_baggage_refund_columns(conn: Connection) -> None:
    """0007：报价明细增加行李额/退改签属性（未知为空）。"""
    _add_column_if_missing(conn, "flight_offer_snapshots", "baggage_kg", "baggage_kg INTEGER")
    _add_column_if_missing(conn, "flight_offer_snapshots", "refundable", "refundable BOOLEAN")
    _add_column_if_missing(conn, "flight_offer_snapshots", "changeable", "changeable BOOLEAN")


def _migrate_payment_monitor_and_warning(conn: Connection) -> None:
    """0006：待付款期间行情监测状态与到期前催办幂等时间。"""
    _add_column_if_missing(
        conn, "delegation_orders", "payment_monitor_state", "payment_monitor_state JSON"
    )
    _add_column_if_missing(
        conn, "delegation_orders", "payment_warned_at", "payment_warned_at DATETIME"
    )


def _migrate_deferred_events_table(conn: Connection) -> None:
    """0005：免打扰暂存事件持久化表（重启不丢；新库已由模型建表，此迁移幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS deferred_events ("
            "id INTEGER PRIMARY KEY, "
            "event_id VARCHAR(64) NOT NULL UNIQUE, "
            "payload JSON, "
            "created_at DATETIME)"
        )
    )


def _migrate_decision_card_fare_source(conn: Connection) -> None:
    """0012：决策卡记录费用核价来源（官方页面实测/AI 模拟估算/本地规则），旧数据为空。"""
    _add_column_if_missing(
        conn, "decision_cards", "fare_source", "fare_source VARCHAR(32)"
    )


def _migrate_notification_delivery_user_id(conn: Connection) -> None:
    """0013：通知 outbox 记录归属用户，用户删除/演示隔离时可彻底清理关联载荷。"""
    _add_column_if_missing(
        conn, "notification_deliveries", "user_id", "user_id VARCHAR(64)"
    )


def _migrate_user_ai_settings(conn: Connection) -> None:
    """0014：用户级 AI 数据边界（仅本地 AI 开关；默认允许云端）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS user_ai_settings ("
            "user_id VARCHAR(64) PRIMARY KEY, "
            "cloud_ai_enabled BOOLEAN NOT NULL DEFAULT 1, "
            "updated_at DATETIME)"
        )
    )


def _migrate_offer_duration_columns(conn: Connection) -> None:
    """0015：报价明细补充到达时间与飞行时长（Pareto 组合优化需要；旧数据为空）。"""
    _add_column_if_missing(conn, "flight_offer_snapshots", "arr_time", "arr_time VARCHAR(8)")
    _add_column_if_missing(conn, "flight_offer_snapshots", "duration_min", "duration_min INTEGER")


def _migrate_agent_sessions_and_runs(conn: Connection) -> None:
    """0011：AI 智能体会话（多轮记忆/待确认方案）与运行轨迹表（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS agent_sessions ("
            "id INTEGER PRIMARY KEY, "
            "session_id VARCHAR(64) NOT NULL UNIQUE, "
            "user_id VARCHAR(64) NOT NULL, "
            "title VARCHAR(120) NOT NULL DEFAULT '', "
            "workflow VARCHAR(32) NOT NULL DEFAULT 'concierge', "
            "channel VARCHAR(16) NOT NULL DEFAULT 'api', "
            "status VARCHAR(16) NOT NULL DEFAULT 'active', "
            "context JSON NOT NULL, "
            "turn_count INTEGER NOT NULL DEFAULT 0, "
            "created_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_agent_sessions_user_id ON agent_sessions (user_id)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS agent_runs ("
            "id INTEGER PRIMARY KEY, "
            "run_id VARCHAR(64) NOT NULL UNIQUE, "
            "session_id VARCHAR(64) NOT NULL, "
            "user_id VARCHAR(64) NOT NULL, "
            "channel VARCHAR(16) NOT NULL DEFAULT 'api', "
            "workflow VARCHAR(32) NOT NULL DEFAULT 'concierge', "
            "input_text TEXT NOT NULL DEFAULT '', "
            "reply TEXT NOT NULL DEFAULT '', "
            "status VARCHAR(24) NOT NULL DEFAULT 'completed', "
            "mode VARCHAR(16) NOT NULL DEFAULT 'local', "
            "provider VARCHAR(32) NOT NULL DEFAULT 'local', "
            "model VARCHAR(96) NOT NULL DEFAULT '', "
            "plan JSON NOT NULL, "
            "steps JSON NOT NULL, "
            "sources JSON NOT NULL, "
            "proposals JSON NOT NULL, "
            "guardrails JSON NOT NULL, "
            "fallback_reason VARCHAR(320), "
            "latency_ms INTEGER NOT NULL DEFAULT 0, "
            "invocation_id INTEGER, "
            "created_at DATETIME NOT NULL)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_agent_runs_session_id ON agent_runs (session_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_agent_runs_user_id ON agent_runs (user_id)")
    )


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=BASELINE_VERSION, name="baseline schema managed by SQLAlchemy models"),
    Migration(
        version="0002_fare_breakdown_and_price_basis",
        name="decision card fare breakdown + snapshot price basis",
        apply=_migrate_fare_breakdown_and_price_basis,
    ),
    Migration(
        version="0003_audit_chain_hmac_signature",
        name="receipt audit chain optional HMAC signature",
        apply=_migrate_audit_chain_hmac_signature,
    ),
    Migration(
        version="0004_roundtrip_payment_and_notify_tracking",
        name="round-trip leg progress + payment deadline + notification dedupe context",
        apply=_migrate_roundtrip_payment_and_notify_tracking,
    ),
    Migration(
        version="0005_deferred_events_table",
        name="persist quiet-hours deferred candidate events",
        apply=_migrate_deferred_events_table,
    ),
    Migration(
        version="0006_payment_monitor_and_warning",
        name="awaiting-payment price/link monitoring state + payment warning idempotency",
        apply=_migrate_payment_monitor_and_warning,
    ),
    Migration(
        version="0007_offer_baggage_refund_columns",
        name="offer snapshot baggage allowance and refund/change flags",
        apply=_migrate_offer_baggage_refund_columns,
    ),
    Migration(
        version="0008_decision_card_passenger_breakdown",
        name="decision card passenger mix fare breakdown",
        apply=_migrate_decision_card_passenger_breakdown,
    ),
    Migration(
        version="0009_decision_card_tax_column",
        name="decision card international tax estimate column",
        apply=_migrate_decision_card_tax_column,
    ),
    Migration(
        version="0010_decision_card_fare_policy",
        name="decision card refund/change fare policy estimate",
        apply=_migrate_decision_card_fare_policy,
    ),
    Migration(
        version="0011_agent_sessions_and_runs",
        name="agent session memory and run traces",
        apply=_migrate_agent_sessions_and_runs,
    ),
    Migration(
        version="0012_decision_card_fare_source",
        name="decision card fare verification source",
        apply=_migrate_decision_card_fare_source,
    ),
    Migration(
        version="0013_notification_delivery_user_id",
        name="notification outbox owner user_id for data deletion/isolation",
        apply=_migrate_notification_delivery_user_id,
    ),
    Migration(
        version="0014_user_ai_settings",
        name="per-user cloud AI data boundary preference",
        apply=_migrate_user_ai_settings,
    ),
    Migration(
        version="0015_offer_duration_columns",
        name="offer snapshot arrival time and duration for Pareto alternatives",
        apply=_migrate_offer_duration_columns,
    ),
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
