"""数据生命周期治理：清理超过保留期的巡检日志/行情快照/已结束通知 outbox 记录。

- 手动：`backend/scripts/prune_data.py --days 90 [--dry-run]`；
- 自动：运行时 `RetentionScheduler` 按保留期周期在清扫钩子中触发（可配置开关/周期/天数）；
- 支持 dry_run 只统计不删除，便于备份前评估；pending 通知与仍被决策卡引用的
  monitor_events 保留。
"""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, select
from sqlalchemy.orm import sessionmaker

from app.models import (
    AdminSession,
    DecisionCard,
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    MonitorEvent,
    NotificationChannelEvent,
    NotificationDelivery,
    OrderPollDiagnostic,
    RateLimitEvent,
)
from app.services.backup import sqlite_file_path
from app.services.clock import now_utc

logger = logging.getLogger(__name__)


def database_size_bytes(database_url: str) -> int:
    """当前文件型 SQLite 数据库占用（主文件 + WAL + SHM）；内存库/非 SQLite 返回 0。"""
    path = sqlite_file_path(database_url)
    if path is None:
        return 0
    total = 0
    for candidate in (path, path.with_name(path.name + "-wal"), path.with_name(path.name + "-shm")):
        try:
            if candidate.exists():
                total += candidate.stat().st_size
        except OSError:
            continue
    return total


def prune_old_data(
    session_factory: sessionmaker,
    *,
    days: int = 90,
    dry_run: bool = False,
    now_fn=None,
) -> dict:
    retention_days = max(1, int(days))
    cutoff = (now_fn or now_utc)() - timedelta(days=retention_days)
    plan = [
        ("flight_poll_logs", FlightPollLog, FlightPollLog.created_at),
        ("flight_price_snapshots", FlightPriceSnapshot, FlightPriceSnapshot.checked_at),
        ("flight_offer_snapshots", FlightOfferSnapshot, FlightOfferSnapshot.observed_at),
        ("order_poll_diagnostics", OrderPollDiagnostic, OrderPollDiagnostic.created_at),
        ("notification_channel_events", NotificationChannelEvent, NotificationChannelEvent.created_at),
    ]
    result: dict = {"days": retention_days, "cutoff": cutoff.isoformat(), "dry_run": dry_run, "deleted": {}}
    with session_factory.begin() as session:
        for name, model, column in plan:
            count = int(
                session.scalar(select(func.count()).select_from(model).where(column < cutoff)) or 0
            )
            result["deleted"][name] = count
            if not dry_run and count:
                session.execute(
                    delete(model).where(column < cutoff).execution_options(synchronize_session=False)
                )
        outbox_count = int(
            session.scalar(
                select(func.count())
                .select_from(NotificationDelivery)
                .where(
                    NotificationDelivery.status.in_(["sent", "dead"]),
                    NotificationDelivery.updated_at < cutoff,
                )
            )
            or 0
        )
        result["deleted"]["notification_deliveries"] = outbox_count
        if not dry_run and outbox_count:
            session.execute(
                delete(NotificationDelivery)
                .where(
                    NotificationDelivery.status.in_(["sent", "dead"]),
                    NotificationDelivery.updated_at < cutoff,
                )
                .execution_options(synchronize_session=False)
            )
        # 过期市场事件：未被任何决策卡引用（DecisionCard.event_id -> MonitorEvent.id）的旧事件才清理
        referenced = select(DecisionCard.event_id).where(DecisionCard.event_id.is_not(None))
        event_conditions = [MonitorEvent.occurred_at < cutoff, ~MonitorEvent.id.in_(referenced)]
        event_count = int(
            session.scalar(
                select(func.count()).select_from(MonitorEvent).where(*event_conditions)
            )
            or 0
        )
        result["deleted"]["monitor_events"] = event_count
        if not dry_run and event_count:
            session.execute(
                delete(MonitorEvent)
                .where(*event_conditions)
                .execution_options(synchronize_session=False)
            )
        # 数据库后端限流事件（ts 为 epoch 秒）：按保留期清理所有过期桶
        cutoff_ts = cutoff.replace(tzinfo=timezone.utc).timestamp()
        rate_limit_count = int(
            session.scalar(
                select(func.count())
                .select_from(RateLimitEvent)
                .where(RateLimitEvent.ts < cutoff_ts)
            )
            or 0
        )
        result["deleted"]["rate_limit_events"] = rate_limit_count
        if not dry_run and rate_limit_count:
            session.execute(
                delete(RateLimitEvent)
                .where(RateLimitEvent.ts < cutoff_ts)
                .execution_options(synchronize_session=False)
            )
        # 过期/已吊销较久的管理员会话（含 jti 记录）按保留期清理
        admin_session_count = int(
            session.scalar(
                select(func.count())
                .select_from(AdminSession)
                .where(AdminSession.expires_at < cutoff)
            )
            or 0
        )
        result["deleted"]["admin_sessions"] = admin_session_count
        if not dry_run and admin_session_count:
            session.execute(
                delete(AdminSession)
                .where(AdminSession.expires_at < cutoff)
                .execution_options(synchronize_session=False)
            )
    result["total"] = sum(result["deleted"].values())
    return result


class RetentionScheduler:
    """按周期自动执行保留期清理（进程内节流；跨进程由清扫器租约锁保证单实例执行）。"""

    def __init__(
        self,
        session_factory: sessionmaker,
        *,
        enabled: bool = True,
        days: int = 90,
        interval_seconds: float = 86400.0,
        now_fn=None,
        on_pruned=None,
    ) -> None:
        self._session_factory = session_factory
        self._enabled = bool(enabled)
        self._days = max(1, int(days))
        self._interval = max(1.0, float(interval_seconds))
        self._now_fn = now_fn or now_utc
        self._on_pruned = on_pruned
        self._last_run = self._now_fn()
        self._lock = threading.Lock()

    def due(self, now: datetime | None = None) -> bool:
        if not self._enabled:
            return False
        current = now or self._now_fn()
        return (current - self._last_run).total_seconds() >= self._interval

    def maybe_run(self, now: datetime | None = None) -> dict | None:
        if not self.due(now):
            return None
        with self._lock:
            current = now or self._now_fn()
            if (current - self._last_run).total_seconds() < self._interval:
                return None
            self._last_run = current
            try:
                result = prune_old_data(
                    self._session_factory, days=self._days, dry_run=False, now_fn=lambda: current
                )
                if result.get("total"):
                    logger.info("auto retention pruned: %s", result["deleted"])
                if self._on_pruned is not None:
                    self._on_pruned(result)
                return result
            except Exception:  # noqa: BLE001  # 自动清理失败不影响主链路
                logger.exception("自动保留期清理失败（忽略）")
                return None


__all__ = ["RetentionScheduler", "database_size_bytes", "prune_old_data"]
