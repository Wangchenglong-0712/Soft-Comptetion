"""数据生命周期测试：SQLite 在线备份/恢复、自动保留期清理与容量指标。"""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta

from app.config import get_settings
from app.models import DecisionCard, MonitorEvent
from app.enums import EventChannel, EventSource, EventType
from app.services.backup import (
    auto_backup_before_demo_reset,
    backup_sqlite_database,
    restore_sqlite_database,
)
from app.services.retention import RetentionScheduler, database_size_bytes, prune_old_data
from scripts import backup_db


def _url(path) -> str:
    return "sqlite:///" + path.as_posix()


def test_backup_restore_service_and_cli_roundtrip(tmp_path, monkeypatch):
    db_path = tmp_path / "app.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (k TEXT PRIMARY KEY, v TEXT)")
    conn.execute("INSERT INTO t VALUES ('a', 'original')")
    conn.commit()
    conn.close()

    first = tmp_path / "backup.db"
    result = backup_sqlite_database(_url(db_path), first)
    assert result["integrity"] == "ok"
    assert first.exists()

    conn = sqlite3.connect(db_path)
    conn.execute("UPDATE t SET v='changed' WHERE k='a'")
    conn.commit()
    conn.close()

    restored = restore_sqlite_database(_url(db_path), first)
    assert restored["integrity"] == "ok"
    assert restored["safety_backup"] and "pre_restore" in restored["safety_backup"]
    conn = sqlite3.connect(db_path)
    assert conn.execute("SELECT v FROM t WHERE k='a'").fetchone()[0] == "original"
    conn.close()

    # CLI：通过环境变量指定 DATABASE_URL，验证 backup / restore / list 子命令
    monkeypatch.setenv("DATABASE_URL", _url(db_path))
    get_settings.cache_clear()
    try:
        cli_backup = tmp_path / "cli_backup.db"
        assert backup_db.main(["backup", "--output", str(cli_backup)]) == 0
        conn = sqlite3.connect(db_path)
        conn.execute("UPDATE t SET v='changed-again' WHERE k='a'")
        conn.commit()
        conn.close()
        assert backup_db.main(["restore", "--input", str(first)]) == 2  # 未 --yes 拒绝
        assert backup_db.main(["restore", "--input", str(cli_backup), "--yes"]) == 0
        conn = sqlite3.connect(db_path)
        assert conn.execute("SELECT v FROM t WHERE k='a'").fetchone()[0] == "original"
        conn.close()
        assert backup_db.main(["list"]) == 0
    finally:
        get_settings.cache_clear()


def test_auto_backup_before_demo_reset_keeps_latest_n(tmp_path):
    db_path = tmp_path / "data.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (v TEXT)")
    conn.commit()
    conn.close()
    paths = [auto_backup_before_demo_reset(_url(db_path), keep=2) for _ in range(3)]
    assert all(paths)
    backups = sorted((tmp_path / "backups").glob("demo_reset_*.db"))
    assert len(backups) == 2
    assert database_size_bytes(_url(db_path)) > 0


def test_prune_cleans_unreferenced_monitor_events_and_scheduler_runs(session_factory):
    now = datetime(2026, 12, 22, 12, 0, 0)
    old = now - timedelta(days=120)
    with session_factory.begin() as session:
        referenced = MonitorEvent(
            event_id="evt-old-referenced",
            source=EventSource.FLIGHT,
            channel=EventChannel.OFFICIAL,
            type=EventType.PRICE_DROP,
            payload={},
            occurred_at=old,
        )
        session.add_all(
            [
                MonitorEvent(
                    event_id="evt-old-free",
                    source=EventSource.FLIGHT,
                    channel=EventChannel.OFFICIAL,
                    type=EventType.PRICE_DROP,
                    payload={},
                    occurred_at=old,
                ),
                referenced,
            ]
        )
        session.flush()
        session.add(
            DecisionCard(
                order_id=1,
                event_id=referenced.id,
                title="old card",
                price=1,
                quantity=1,
                deadline_at=old,
            )
        )

    dry = prune_old_data(session_factory, days=90, dry_run=True, now_fn=lambda: now)
    assert dry["deleted"]["monitor_events"] == 1

    scheduler = RetentionScheduler(
        session_factory, enabled=True, days=90, interval_seconds=3600, now_fn=lambda: now
    )
    assert scheduler.maybe_run(now) is None  # 尚未到周期
    result = scheduler.maybe_run(now + timedelta(seconds=3601))
    assert result is not None
    assert result["deleted"]["monitor_events"] == 1
    with session_factory() as session:
        assert session.get(MonitorEvent, "evt-old-free") is None
        assert session.scalars(
            MonitorEvent.__table__.select().where(MonitorEvent.event_id == "evt-old-referenced")
        ).first() is not None


def test_metrics_include_db_size_and_retention_gauges(client):
    text = client.get("/metrics").text
    assert "wingwatch_db_size_bytes" in text
    assert "wingwatch_db_capacity_warning" in text
    assert "wingwatch_retention_auto_enabled 1" in text
