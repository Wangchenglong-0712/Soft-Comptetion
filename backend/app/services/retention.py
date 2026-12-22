"""数据生命周期治理：清理超过保留期的巡检日志/行情快照/已结束通知 outbox 记录。

不自动运行（避免误删），由运维通过 backend/scripts/prune_data.py 手动执行；
支持 dry_run 只统计不删除，便于备份前评估。
"""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.orm import sessionmaker

from app.models import (
    FlightOfferSnapshot,
    FlightPollLog,
    FlightPriceSnapshot,
    NotificationDelivery,
)
from app.services.clock import now_utc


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
    result["total"] = sum(result["deleted"].values())
    return result


__all__ = ["prune_old_data"]
