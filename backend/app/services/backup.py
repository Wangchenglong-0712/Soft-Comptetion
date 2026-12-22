"""SQLite 在线备份/恢复与演示重置前自动备份（零新依赖，使用标准库 sqlite3 backup API）。

使用场景：
- 运维手动备份：`python -X utf8 scripts/backup_db.py backup --output data/backups/xxx.db`
- 恢复演练/故障恢复：`python -X utf8 scripts/backup_db.py restore --input <backup.db> --yes`
  （恢复前请先停止服务；恢复前会自动为当前库再做一份 pre_restore 安全备份）
- 演示重置/预置前：文件库自动落一份备份到 `data/backups/`，只保留最近 N 份。
"""

from __future__ import annotations

import logging
import sqlite3
from datetime import datetime
from pathlib import Path

from app.services.clock import now_utc

logger = logging.getLogger(__name__)


def sqlite_file_path(database_url: str) -> Path | None:
    """从 DATABASE_URL 解析文件型 SQLite 路径；内存库/非 SQLite 返回 None。"""
    url = str(database_url or "")
    if not url.startswith("sqlite:///") or ":memory:" in url:
        return None
    path = url.removeprefix("sqlite:///")
    if not path:
        return None
    return Path(path)


def _integrity_check(conn: sqlite3.Connection) -> str:
    row = conn.execute("PRAGMA integrity_check").fetchone()
    return str(row[0]) if row else "unknown"


def backup_sqlite_database(database_url: str, output_path: str | Path) -> dict:
    """使用 SQLite 在线备份 API 生成一致性备份（包含 WAL 中已提交内容）。"""
    source = sqlite_file_path(database_url)
    if source is None:
        raise ValueError("仅文件型 SQLite 数据库支持备份")
    if not source.exists():
        raise FileNotFoundError(f"数据库文件不存在: {source}")
    target = Path(output_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.with_name(target.name + ".tmp")
    if tmp_target.exists():
        tmp_target.unlink()
    src_conn = sqlite3.connect(str(source))
    dst_conn = sqlite3.connect(str(tmp_target))
    try:
        src_conn.backup(dst_conn)
        result = _integrity_check(dst_conn)
        if result != "ok":
            raise RuntimeError(f"备份完整性校验失败: {result}")
    finally:
        dst_conn.close()
        src_conn.close()
    tmp_target.replace(target)
    return {
        "source": str(source),
        "output": str(target),
        "size_bytes": target.stat().st_size,
        "integrity": "ok",
    }


def restore_sqlite_database(
    database_url: str, backup_path: str | Path, *, safety_backup: bool = True
) -> dict:
    """从备份恢复文件型 SQLite 数据库；默认先为当前库做 pre_restore 安全备份。"""
    target = sqlite_file_path(database_url)
    if target is None:
        raise ValueError("仅文件型 SQLite 数据库支持恢复")
    source = Path(backup_path)
    if not source.exists():
        raise FileNotFoundError(f"备份文件不存在: {source}")
    check = sqlite3.connect(str(source))
    try:
        result = _integrity_check(check)
    finally:
        check.close()
    if result != "ok":
        raise RuntimeError(f"备份文件完整性校验失败: {result}")

    safety_path: str | None = None
    if safety_backup and target.exists():
        stamp = now_utc().strftime("%Y%m%d_%H%M%S")
        safety = target.with_name(f"{target.stem}.pre_restore_{stamp}{target.suffix}")
        backup_sqlite_database(database_url, safety)
        safety_path = str(safety)

    target.parent.mkdir(parents=True, exist_ok=True)
    src_conn = sqlite3.connect(str(source))
    dst_conn = sqlite3.connect(str(target))
    try:
        src_conn.backup(dst_conn)
        restored = _integrity_check(dst_conn)
        if restored != "ok":
            raise RuntimeError(f"恢复后完整性校验失败: {restored}")
    finally:
        dst_conn.close()
        src_conn.close()
    return {
        "target": str(target),
        "input": str(source),
        "safety_backup": safety_path,
        "integrity": "ok",
    }


def auto_backup_before_demo_reset(database_url: str, *, keep: int = 5) -> str | None:
    """演示重置/预置前的自动备份；内存库/非 SQLite 或失败时不影响主流程。"""
    source = sqlite_file_path(database_url)
    if source is None or not source.exists():
        return None
    try:
        backup_dir = source.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        target = backup_dir / f"demo_reset_{source.stem}_{stamp}.db"
        backup_sqlite_database(database_url, target)
        snapshots = sorted(backup_dir.glob("demo_reset_*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
        for stale in snapshots[max(1, int(keep)) :]:
            stale.unlink(missing_ok=True)
        return str(target)
    except Exception:  # noqa: BLE001  # 备份失败只告警，不阻断重置
        logger.exception("演示重置前自动备份失败（忽略）")
        return None


__all__ = [
    "auto_backup_before_demo_reset",
    "backup_sqlite_database",
    "restore_sqlite_database",
    "sqlite_file_path",
]
