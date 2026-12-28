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
    # 可选：回滚函数（仅删除本迁移新增的表/列；回滚可能丢失该列数据，执行前须备份）
    revert: Callable[[Connection], None] | None = None


def _table_columns(conn: Connection, table: str) -> set[str]:
    return {str(row[1]) for row in conn.execute(text(f"PRAGMA table_info({table})")).fetchall()}


def _add_column_if_missing(conn: Connection, table: str, column: str, ddl: str) -> bool:
    """幂等加列：新库由模型 create_all 已建出该列时跳过；旧库补列。"""
    if column in _table_columns(conn, table):
        return False
    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {ddl}"))
    return True


def _drop_column_if_exists(conn: Connection, table: str, column: str) -> bool:
    """幂等删列（SQLite >= 3.35 支持 DROP COLUMN）；表/列不存在时跳过。"""
    if column not in _table_columns(conn, table):
        return False
    conn.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
    return True


def _drop_table_if_exists(conn: Connection, table: str) -> None:
    conn.execute(text(f"DROP TABLE IF EXISTS {table}"))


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


def _revert_fare_breakdown_and_price_basis(conn: Connection) -> None:
    for column in ("ticket_price", "airport_fee", "fuel_surcharge"):
        _drop_column_if_exists(conn, "decision_cards", column)
    _drop_column_if_exists(conn, "flight_price_snapshots", "price_basis")
    _drop_column_if_exists(conn, "flight_offer_snapshots", "price_basis")


def _migrate_audit_chain_hmac_signature(conn: Connection) -> None:
    """0003：审计链锚点增加可选 HMAC 签名列（旧数据为空，校验时按配置补签）。"""
    _add_column_if_missing(conn, "receipt_audit_chain", "signature", "signature VARCHAR(64)")


def _revert_audit_chain_hmac_signature(conn: Connection) -> None:
    _drop_column_if_exists(conn, "receipt_audit_chain", "signature")


def _revert_roundtrip_payment_and_notify_tracking(conn: Connection) -> None:
    for column in (
        "leg_progress",
        "payment_leg",
        "payment_deadline_at",
        "last_notified_at",
        "last_notified_date",
        "last_notified_flight",
    ):
        _drop_column_if_exists(conn, "delegation_orders", column)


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


def _revert_decision_card_fare_policy(conn: Connection) -> None:
    _drop_column_if_exists(conn, "decision_cards", "fare_policy")


def _migrate_decision_card_tax_column(conn: Connection) -> None:
    """0009：决策卡增加国际/港澳台航线境外税费估算列（旧数据为空）。"""
    _add_column_if_missing(conn, "decision_cards", "tax", "tax INTEGER")


def _revert_decision_card_tax_column(conn: Connection) -> None:
    _drop_column_if_exists(conn, "decision_cards", "tax")


def _migrate_decision_card_passenger_breakdown(conn: Connection) -> None:
    """0008：决策卡增加乘客构成/整单总价明细列（旧数据为空）。"""
    _add_column_if_missing(
        conn, "decision_cards", "passenger_breakdown", "passenger_breakdown JSON"
    )


def _revert_decision_card_passenger_breakdown(conn: Connection) -> None:
    _drop_column_if_exists(conn, "decision_cards", "passenger_breakdown")


def _migrate_offer_baggage_refund_columns(conn: Connection) -> None:
    """0007：报价明细增加行李额/退改签属性（未知为空）。"""
    _add_column_if_missing(conn, "flight_offer_snapshots", "baggage_kg", "baggage_kg INTEGER")
    _add_column_if_missing(conn, "flight_offer_snapshots", "refundable", "refundable BOOLEAN")
    _add_column_if_missing(conn, "flight_offer_snapshots", "changeable", "changeable BOOLEAN")


def _revert_offer_baggage_refund_columns(conn: Connection) -> None:
    for column in ("baggage_kg", "refundable", "changeable"):
        _drop_column_if_exists(conn, "flight_offer_snapshots", column)


def _migrate_payment_monitor_and_warning(conn: Connection) -> None:
    """0006：待付款期间行情监测状态与到期前催办幂等时间。"""
    _add_column_if_missing(
        conn, "delegation_orders", "payment_monitor_state", "payment_monitor_state JSON"
    )
    _add_column_if_missing(
        conn, "delegation_orders", "payment_warned_at", "payment_warned_at DATETIME"
    )


def _revert_payment_monitor_and_warning(conn: Connection) -> None:
    _drop_column_if_exists(conn, "delegation_orders", "payment_monitor_state")
    _drop_column_if_exists(conn, "delegation_orders", "payment_warned_at")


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


def _revert_deferred_events_table(conn: Connection) -> None:
    _drop_table_if_exists(conn, "deferred_events")


def _migrate_decision_card_fare_source(conn: Connection) -> None:
    """0012：决策卡记录费用核价来源（官方页面实测/AI 模拟估算/本地规则），旧数据为空。"""
    _add_column_if_missing(
        conn, "decision_cards", "fare_source", "fare_source VARCHAR(32)"
    )


def _revert_decision_card_fare_source(conn: Connection) -> None:
    _drop_column_if_exists(conn, "decision_cards", "fare_source")


def _migrate_notification_delivery_user_id(conn: Connection) -> None:
    """0013：通知 outbox 记录归属用户，用户删除/演示隔离时可彻底清理关联载荷。"""
    _add_column_if_missing(
        conn, "notification_deliveries", "user_id", "user_id VARCHAR(64)"
    )


def _revert_notification_delivery_user_id(conn: Connection) -> None:
    conn.execute(text("DROP INDEX IF EXISTS ix_notification_deliveries_user_id"))
    _drop_column_if_exists(conn, "notification_deliveries", "user_id")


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


def _migrate_daily_briefs(conn: Connection) -> None:
    """0017：AI 主动守候日报（同一用户同一本地日期唯一；新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS daily_briefs ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "brief_date VARCHAR(16) NOT NULL, "
            "source VARCHAR(32) NOT NULL DEFAULT 'local_model', "
            "payload JSON NOT NULL, "
            "created_at DATETIME, "
            "CONSTRAINT uq_daily_briefs_user_date UNIQUE (user_id, brief_date))"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_daily_briefs_user_id ON daily_briefs (user_id)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_daily_briefs_created_at ON daily_briefs (created_at)"
        )
    )


def _revert_daily_briefs(conn: Connection) -> None:
    _drop_table_if_exists(conn, "daily_briefs")


def _migrate_web_push_tables(conn: Connection) -> None:
    """0016：Web Push 订阅表与自托管演示 VAPID 密钥表（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS web_push_subscriptions ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "endpoint VARCHAR(1024) NOT NULL UNIQUE, "
            "p256dh VARCHAR(256) NOT NULL, "
            "auth VARCHAR(128) NOT NULL, "
            "user_agent VARCHAR(256) NOT NULL DEFAULT '', "
            "created_at DATETIME, "
            "last_success_at DATETIME, "
            "failure_count INTEGER NOT NULL DEFAULT 0, "
            "last_error VARCHAR(256))"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_web_push_subscriptions_user_id "
            "ON web_push_subscriptions (user_id)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS web_push_keys ("
            "id INTEGER PRIMARY KEY, "
            "public_key VARCHAR(128) NOT NULL, "
            "private_key VARCHAR(128) NOT NULL, "
            "created_at DATETIME)"
        )
    )


def _revert_web_push_tables(conn: Connection) -> None:
    _drop_table_if_exists(conn, "web_push_subscriptions")
    _drop_table_if_exists(conn, "web_push_keys")


def _revert_user_ai_settings(conn: Connection) -> None:
    _drop_table_if_exists(conn, "user_ai_settings")


def _migrate_offer_duration_columns(conn: Connection) -> None:
    """0015：报价明细补充到达时间与飞行时长（Pareto 组合优化需要；旧数据为空）。"""
    _add_column_if_missing(conn, "flight_offer_snapshots", "arr_time", "arr_time VARCHAR(8)")
    _add_column_if_missing(conn, "flight_offer_snapshots", "duration_min", "duration_min INTEGER")


def _revert_offer_duration_columns(conn: Connection) -> None:
    _drop_column_if_exists(conn, "flight_offer_snapshots", "arr_time")
    _drop_column_if_exists(conn, "flight_offer_snapshots", "duration_min")


def _revert_agent_sessions_and_runs(conn: Connection) -> None:
    _drop_table_if_exists(conn, "agent_runs")
    _drop_table_if_exists(conn, "agent_sessions")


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


def _migrate_order_poll_diagnostics(conn: Connection) -> None:
    """0018：真实巡检未命中诊断表（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS order_poll_diagnostics ("
            "id INTEGER PRIMARY KEY, "
            "order_id INTEGER NOT NULL, "
            "route VARCHAR(64) NOT NULL DEFAULT '', "
            "query_dates VARCHAR(160) NOT NULL DEFAULT '', "
            "total_quotes INTEGER NOT NULL DEFAULT 0, "
            "eligible INTEGER NOT NULL DEFAULT 0, "
            "in_budget INTEGER NOT NULL DEFAULT 0, "
            "outcome VARCHAR(32) NOT NULL DEFAULT 'no_quotes', "
            "rejected JSON NOT NULL, "
            "created_at DATETIME)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_order_poll_diagnostics_order_id "
            "ON order_poll_diagnostics (order_id)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_order_poll_diagnostics_created_at "
            "ON order_poll_diagnostics (created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_order_poll_diagnostics_order_created "
            "ON order_poll_diagnostics (order_id, created_at)"
        )
    )


def _revert_order_poll_diagnostics(conn: Connection) -> None:
    _drop_table_if_exists(conn, "order_poll_diagnostics")


def _migrate_calendar_subscriptions(conn: Connection) -> None:
    """0019：系统日历只读订阅令牌表（仅存 token SHA-256 摘要；新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS calendar_subscriptions ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "token_hash VARCHAR(64) NOT NULL, "
            "label VARCHAR(64) NOT NULL DEFAULT '我的望航行程', "
            "created_at DATETIME, "
            "last_used_at DATETIME)"
        )
    )
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_calendar_subscriptions_user_id "
            "ON calendar_subscriptions (user_id)"
        )
    )
    conn.execute(
        text(
            "CREATE UNIQUE INDEX IF NOT EXISTS ix_calendar_subscriptions_token_hash "
            "ON calendar_subscriptions (token_hash)"
        )
    )


def _revert_calendar_subscriptions(conn: Connection) -> None:
    _drop_table_if_exists(conn, "calendar_subscriptions")


def _migrate_admin_action_logs(conn: Connection) -> None:
    """0020：具名管理员写操作归属审计表（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS admin_action_logs ("
            "id INTEGER PRIMARY KEY, "
            "actor VARCHAR(32) NOT NULL, "
            "method VARCHAR(8) NOT NULL, "
            "path VARCHAR(256) NOT NULL, "
            "status_code INTEGER NOT NULL, "
            "created_at DATETIME)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_admin_action_logs_actor ON admin_action_logs (actor)")
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_admin_action_logs_created_at "
            "ON admin_action_logs (created_at)"
        )
    )


def _revert_admin_action_logs(conn: Connection) -> None:
    _drop_table_if_exists(conn, "admin_action_logs")


def _migrate_notification_channel_events(conn: Connection) -> None:
    """0021：通知通道最近投递结果事件表（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS notification_channel_events ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "channel VARCHAR(32) NOT NULL, "
            "kind VARCHAR(32) NOT NULL DEFAULT 'decision_card', "
            "ok BOOLEAN NOT NULL DEFAULT 1, "
            "error VARCHAR(300), "
            "created_at DATETIME)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_notification_channel_events_user_created "
            "ON notification_channel_events (user_id, created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_notification_channel_events_user_channel "
            "ON notification_channel_events (user_id, channel)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_notification_channel_events_created_at "
            "ON notification_channel_events (created_at)"
        )
    )


def _revert_notification_channel_events(conn: Connection) -> None:
    _drop_table_if_exists(conn, "notification_channel_events")


def _migrate_order_scheduler_states(conn: Connection) -> None:
    """0022：真实盯票调度状态持久化（重启/多实例共享 last_polled_at）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS order_scheduler_states ("
            "order_id INTEGER PRIMARY KEY, "
            "last_polled_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL, "
            "FOREIGN KEY(order_id) REFERENCES delegation_orders(id) ON DELETE CASCADE)"
        )
    )


def _revert_order_scheduler_states(conn: Connection) -> None:
    _drop_table_if_exists(conn, "order_scheduler_states")


def _migrate_admin_sessions(conn: Connection) -> None:
    """0023：可吊销管理员会话 + TOTP 防重放计数（新库已由模型建表，幂等）。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS admin_sessions ("
            "jti VARCHAR(64) PRIMARY KEY, "
            "actor VARCHAR(64) NOT NULL, "
            "created_at DATETIME NOT NULL, "
            "expires_at DATETIME NOT NULL, "
            "revoked_at DATETIME)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_admin_sessions_expires_at "
            "ON admin_sessions (expires_at)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS admin_totp_counters ("
            "fingerprint VARCHAR(64) PRIMARY KEY, "
            "last_counter INTEGER NOT NULL, "
            "updated_at DATETIME NOT NULL)"
        )
    )


def _revert_admin_sessions(conn: Connection) -> None:
    _drop_table_if_exists(conn, "admin_sessions")
    _drop_table_if_exists(conn, "admin_totp_counters")


def _migrate_ai_token_usage(conn: Connection) -> None:
    """0024：AI 调用审计记录云端 token 用量（prompt/completion/total，旧行默认 0）。"""
    _add_column_if_missing(
        conn, "ai_invocations", "prompt_tokens", "prompt_tokens INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(
        conn, "ai_invocations", "completion_tokens", "completion_tokens INTEGER NOT NULL DEFAULT 0"
    )
    _add_column_if_missing(
        conn, "ai_invocations", "total_tokens", "total_tokens INTEGER NOT NULL DEFAULT 0"
    )


def _revert_ai_token_usage(conn: Connection) -> None:
    for column in ("prompt_tokens", "completion_tokens", "total_tokens"):
        _drop_column_if_exists(conn, "ai_invocations", column)


def _migrate_ai_watch_director(conn: Connection) -> None:
    """0025：AI 主理值守（值守日志/策略建议/可逆小代办）+ 委托分级授权字段。"""
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS ai_watch_logs ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "order_id INTEGER, "
            "trigger VARCHAR(32) NOT NULL DEFAULT 'poll', "
            "action VARCHAR(32) NOT NULL DEFAULT 'silent', "
            "summary VARCHAR(400) NOT NULL DEFAULT '', "
            "reason VARCHAR(400) NOT NULL DEFAULT '', "
            "detail JSON, "
            "invocation_id INTEGER, "
            "created_at DATETIME NOT NULL)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_user_id ON ai_watch_logs (user_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_order_id ON ai_watch_logs (order_id)")
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_user_created "
            "ON ai_watch_logs (user_id, created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_order_created "
            "ON ai_watch_logs (order_id, created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_action ON ai_watch_logs (action)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_watch_logs_created_at ON ai_watch_logs (created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS ai_strategy_proposals ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "order_id INTEGER NOT NULL, "
            "kind VARCHAR(16) NOT NULL DEFAULT 'adjustment', "
            "status VARCHAR(16) NOT NULL DEFAULT 'pending', "
            "title VARCHAR(160) NOT NULL DEFAULT '', "
            "summary VARCHAR(500) NOT NULL DEFAULT '', "
            "patch JSON, "
            "evidence JSON, "
            "option_id VARCHAR(64), "
            "source VARCHAR(32) NOT NULL DEFAULT 'rules', "
            "mode VARCHAR(16) NOT NULL DEFAULT 'local', "
            "invocation_id INTEGER, "
            "created_at DATETIME NOT NULL, "
            "resolved_at DATETIME, "
            "FOREIGN KEY(order_id) REFERENCES delegation_orders(id) ON DELETE CASCADE)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_user_id ON ai_strategy_proposals (user_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_order_id ON ai_strategy_proposals (order_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_status ON ai_strategy_proposals (status)")
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_order_status "
            "ON ai_strategy_proposals (order_id, status)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_user_created "
            "ON ai_strategy_proposals (user_id, created_at)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_strategy_proposals_created_at ON ai_strategy_proposals (created_at)")
    )
    conn.execute(
        text(
            "CREATE TABLE IF NOT EXISTS ai_auto_actions ("
            "id INTEGER PRIMARY KEY, "
            "user_id VARCHAR(64) NOT NULL, "
            "order_id INTEGER, "
            "action_type VARCHAR(32) NOT NULL, "
            "title VARCHAR(200) NOT NULL DEFAULT '', "
            "summary VARCHAR(500) NOT NULL DEFAULT '', "
            "payload JSON, "
            "undo_payload JSON, "
            "status VARCHAR(16) NOT NULL DEFAULT 'done', "
            "invocation_id INTEGER, "
            "created_at DATETIME NOT NULL, "
            "undone_at DATETIME)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_user_id ON ai_auto_actions (user_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_order_id ON ai_auto_actions (order_id)")
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_status ON ai_auto_actions (status)")
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_user_created "
            "ON ai_auto_actions (user_id, created_at)"
        )
    )
    conn.execute(
        text(
            "CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_order_created "
            "ON ai_auto_actions (order_id, created_at)"
        )
    )
    conn.execute(
        text("CREATE INDEX IF NOT EXISTS ix_ai_auto_actions_created_at ON ai_auto_actions (created_at)")
    )
    _add_column_if_missing(
        conn,
        "delegation_orders",
        "ai_autonomy",
        "ai_autonomy VARCHAR(16) NOT NULL DEFAULT 'advise'",
    )


def _revert_ai_watch_director(conn: Connection) -> None:
    _drop_table_if_exists(conn, "ai_auto_actions")
    _drop_table_if_exists(conn, "ai_strategy_proposals")
    _drop_table_if_exists(conn, "ai_watch_logs")
    _drop_column_if_exists(conn, "delegation_orders", "ai_autonomy")


MIGRATIONS: tuple[Migration, ...] = (
    Migration(version=BASELINE_VERSION, name="baseline schema managed by SQLAlchemy models"),
    Migration(
        version="0002_fare_breakdown_and_price_basis",
        name="decision card fare breakdown + snapshot price basis",
        apply=_migrate_fare_breakdown_and_price_basis,
        revert=_revert_fare_breakdown_and_price_basis,
    ),
    Migration(
        version="0003_audit_chain_hmac_signature",
        name="receipt audit chain optional HMAC signature",
        apply=_migrate_audit_chain_hmac_signature,
        revert=_revert_audit_chain_hmac_signature,
    ),
    Migration(
        version="0004_roundtrip_payment_and_notify_tracking",
        name="round-trip leg progress + payment deadline + notification dedupe context",
        apply=_migrate_roundtrip_payment_and_notify_tracking,
        revert=_revert_roundtrip_payment_and_notify_tracking,
    ),
    Migration(
        version="0005_deferred_events_table",
        name="persist quiet-hours deferred candidate events",
        apply=_migrate_deferred_events_table,
        revert=_revert_deferred_events_table,
    ),
    Migration(
        version="0006_payment_monitor_and_warning",
        name="awaiting-payment price/link monitoring state + payment warning idempotency",
        apply=_migrate_payment_monitor_and_warning,
        revert=_revert_payment_monitor_and_warning,
    ),
    Migration(
        version="0007_offer_baggage_refund_columns",
        name="offer snapshot baggage allowance and refund/change flags",
        apply=_migrate_offer_baggage_refund_columns,
        revert=_revert_offer_baggage_refund_columns,
    ),
    Migration(
        version="0008_decision_card_passenger_breakdown",
        name="decision card passenger mix fare breakdown",
        apply=_migrate_decision_card_passenger_breakdown,
        revert=_revert_decision_card_passenger_breakdown,
    ),
    Migration(
        version="0009_decision_card_tax_column",
        name="decision card international tax estimate column",
        apply=_migrate_decision_card_tax_column,
        revert=_revert_decision_card_tax_column,
    ),
    Migration(
        version="0010_decision_card_fare_policy",
        name="decision card refund/change fare policy estimate",
        apply=_migrate_decision_card_fare_policy,
        revert=_revert_decision_card_fare_policy,
    ),
    Migration(
        version="0011_agent_sessions_and_runs",
        name="agent session memory and run traces",
        apply=_migrate_agent_sessions_and_runs,
        revert=_revert_agent_sessions_and_runs,
    ),
    Migration(
        version="0012_decision_card_fare_source",
        name="decision card fare verification source",
        apply=_migrate_decision_card_fare_source,
        revert=_revert_decision_card_fare_source,
    ),
    Migration(
        version="0013_notification_delivery_user_id",
        name="notification outbox owner user_id for data deletion/isolation",
        apply=_migrate_notification_delivery_user_id,
        revert=_revert_notification_delivery_user_id,
    ),
    Migration(
        version="0014_user_ai_settings",
        name="per-user cloud AI boundary preference",
        apply=_migrate_user_ai_settings,
        revert=_revert_user_ai_settings,
    ),
    Migration(
        version="0015_offer_duration_columns",
        name="offer snapshot arrival time and duration for Pareto alternatives",
        apply=_migrate_offer_duration_columns,
        revert=_revert_offer_duration_columns,
    ),
    Migration(
        version="0016_web_push_subscriptions",
        name="web push subscriptions and self-hosted VAPID key storage",
        apply=_migrate_web_push_tables,
        revert=_revert_web_push_tables,
    ),
    Migration(
        version="0017_daily_briefs",
        name="ai daily brief per user and local date",
        apply=_migrate_daily_briefs,
        revert=_revert_daily_briefs,
    ),
    Migration(
        version="0018_order_poll_diagnostics",
        name="per-order poll filter funnel diagnostics",
        apply=_migrate_order_poll_diagnostics,
        revert=_revert_order_poll_diagnostics,
    ),
    Migration(
        version="0019_calendar_subscriptions",
        name="read-only webcal subscription tokens",
        apply=_migrate_calendar_subscriptions,
        revert=_revert_calendar_subscriptions,
    ),
    Migration(
        version="0020_admin_action_logs",
        name="named admin write-action attribution logs",
        apply=_migrate_admin_action_logs,
        revert=_revert_admin_action_logs,
    ),
    Migration(
        version="0021_notification_channel_events",
        name="per-channel notification delivery outcome events",
        apply=_migrate_notification_channel_events,
        revert=_revert_notification_channel_events,
    ),
    Migration(
        version="0022_order_scheduler_states",
        name="persisted per-order real-flight poll schedule state",
        apply=_migrate_order_scheduler_states,
        revert=_revert_order_scheduler_states,
    ),
    Migration(
        version="0023_admin_sessions",
        name="revocable admin sessions and TOTP replay counters",
        apply=_migrate_admin_sessions,
        revert=_revert_admin_sessions,
    ),
    Migration(
        version="0024_ai_token_usage",
        name="AI invocation token usage (prompt/completion/total)",
        apply=_migrate_ai_token_usage,
        revert=_revert_ai_token_usage,
    ),
    Migration(
        version="0025_ai_watch_director",
        name="AI watch rounds, strategy proposals, reversible auto actions and order autonomy",
        apply=_migrate_ai_watch_director,
        revert=_revert_ai_watch_director,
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


def rollback_migrations(
    engine: Engine,
    target_version: str,
    migrations: Iterable[Migration] = MIGRATIONS,
) -> list[str]:
    """回滚到指定版本（保留 target_version 本身；只回滚版本号大于 target 的迁移）。

    注意：回滚会删除对应迁移新增的表/列（列内数据不可恢复），执行前请先备份数据库。
    """
    ordered = sorted(migrations, key=lambda item: item.version)
    known = {item.version for item in ordered}
    if target_version not in known:
        raise ValueError(f"未知目标版本: {target_version}")
    by_version = {item.version: item for item in ordered}
    rolled_back: list[str] = []
    with engine.begin() as conn:
        ensure_migration_table(conn)
        applied = [
            str(version)
            for version in conn.execute(
                text("SELECT version FROM schema_migrations ORDER BY version DESC")
            ).scalars()
        ]
        for version in applied:
            if version <= target_version:
                break
            migration = by_version.get(version)
            if migration is None:
                raise ValueError(f"数据库中的迁移版本不在当前代码定义中: {version}")
            if migration.revert is None:
                raise ValueError(f"迁移 {version} 未定义回滚函数，无法自动回滚")
            migration.revert(conn)
            conn.execute(
                text("DELETE FROM schema_migrations WHERE version = :version"),
                {"version": version},
            )
            rolled_back.append(version)
    return rolled_back
