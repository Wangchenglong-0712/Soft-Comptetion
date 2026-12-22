"""备份/恢复演练脚本（零新依赖，使用独立临时目录，不触碰当前数据库）。

用法（backend/ 目录）：
    python -X utf8 scripts/backup_drill.py
    python -X utf8 scripts/backup_drill.py --json

演练步骤：建含 WAL 写入的临时库 → 在线备份并校验完整性 → 篡改源库 → 恢复并生成
pre_restore 安全备份 → 校验数据与临时备份全部还原。适合定期执行/接入 CI。
"""

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.backup import (  # noqa: E402
    backup_sqlite_database,
    restore_sqlite_database,
)


def run_backup_restore_drill() -> dict:
    """在独立临时目录内完成一次备份 → 篡改 → 恢复 → 校验演练。"""
    steps: list[str] = []
    with tempfile.TemporaryDirectory(prefix="ww-backup-drill-") as tmp:
        base = Path(tmp)
        source = base / "drill.db"
        backup = base / "backup.db"
        url = "sqlite:///" + str(source).replace("\\", "/")
        conn = sqlite3.connect(str(source))
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE drill_items (id INTEGER PRIMARY KEY, note TEXT NOT NULL)")
            conn.executemany(
                "INSERT INTO drill_items (id, note) VALUES (?, ?)",
                [(1, "alpha"), (2, "beta"), (3, "gamma")],
            )
            conn.commit()
            steps.append("seed_source_db_with_wal")
            result = backup_sqlite_database(url, backup)
            assert result["integrity"] == "ok" and backup.exists()
            steps.append("online_backup_and_integrity_ok")
            # 模拟误删/事故：源库数据发生变化
            conn.execute("DELETE FROM drill_items")
            conn.commit()
            steps.append("mutate_source_db")
        finally:
            conn.close()
        restored = restore_sqlite_database(url, backup, safety_backup=True)
        assert restored["integrity"] == "ok"
        safety = Path(restored["safety_backup"]) if restored["safety_backup"] else None
        if safety is None or not safety.exists():
            raise RuntimeError("恢复前安全备份未生成")
        steps.append("restore_with_pre_restore_safety_backup")
        check = sqlite3.connect(str(source))
        try:
            rows = check.execute("SELECT id, note FROM drill_items ORDER BY id").fetchall()
            integrity = str(check.execute("PRAGMA integrity_check").fetchone()[0])
        finally:
            check.close()
        if rows != [(1, "alpha"), (2, "beta"), (3, "gamma")] or integrity != "ok":
            raise RuntimeError(f"恢复后校验失败: rows={rows} integrity={integrity}")
        steps.append("verify_rows_and_integrity_ok")
        safety_check = sqlite3.connect(str(safety))
        try:
            safety_rows = safety_check.execute("SELECT COUNT(*) FROM drill_items").fetchone()[0]
        finally:
            safety_check.close()
        if int(safety_rows) != 0:
            raise RuntimeError("pre_restore 安全备份内容不符合预期")
        steps.append("verify_pre_restore_safety_backup")
    return {"ok": True, "steps": steps}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch backup/restore drill")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        result = run_backup_restore_drill()
    except Exception as exc:  # noqa: BLE001
        print(f"backup drill failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("backup/restore drill OK: " + " -> ".join(result["steps"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
