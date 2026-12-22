"""SQLite 在线备份/恢复命令行工具（零新依赖）。

用法（backend/ 目录；数据库路径取 DATABASE_URL 或 backend/.env 配置）：
    python -X utf8 scripts/backup_db.py backup --output data/backups/manual.db
    python -X utf8 scripts/backup_db.py restore --input data/backups/manual.db --yes
    python -X utf8 scripts/backup_db.py list

恢复前请停止服务进程；restore 默认先为当前库生成 pre_restore 安全备份。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.services.backup import (
    backup_sqlite_database,
    restore_sqlite_database,
    sqlite_file_path,
)


def _database_url() -> str:
    return get_settings().database_url


def _cmd_backup(args: argparse.Namespace) -> int:
    url = _database_url()
    source = sqlite_file_path(url)
    if source is None:
        print("仅文件型 SQLite 数据库支持备份", file=sys.stderr)
        return 2
    output = Path(args.output) if args.output else source.parent / "backups" / "manual.db"
    result = backup_sqlite_database(url, output)
    print(
        f"backup ok: {result['output']} ({result['size_bytes']} bytes, integrity={result['integrity']})"
    )
    return 0


def _cmd_restore(args: argparse.Namespace) -> int:
    if not args.yes:
        print("恢复会覆盖当前数据库，请确认并传入 --yes", file=sys.stderr)
        return 2
    result = restore_sqlite_database(
        _database_url(), args.input, safety_backup=not args.no_safety_backup
    )
    print(
        f"restore ok: {result['target']} (integrity={result['integrity']}, "
        f"safety_backup={result['safety_backup']})"
    )
    return 0


def _cmd_list(args: argparse.Namespace) -> int:  # noqa: ARG001
    source = sqlite_file_path(_database_url())
    if source is None:
        print("仅文件型 SQLite 数据库支持备份列表", file=sys.stderr)
        return 2
    backup_dir = source.parent / "backups"
    if not backup_dir.exists():
        print("(no backups)")
        return 0
    for item in sorted(backup_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True):
        print(f"{item}  {item.stat().st_size} bytes")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch SQLite backup/restore")
    sub = parser.add_subparsers(dest="command", required=True)
    p_backup = sub.add_parser("backup", help="在线备份当前数据库")
    p_backup.add_argument("--output", default="", help="备份输出文件路径（默认 data/backups/manual.db）")
    p_backup.set_defaults(func=_cmd_backup)
    p_restore = sub.add_parser("restore", help="从备份恢复当前数据库（先停服务）")
    p_restore.add_argument("--input", required=True, help="备份文件路径")
    p_restore.add_argument("--yes", action="store_true", help="确认覆盖当前数据库")
    p_restore.add_argument("--no-safety-backup", action="store_true", help="跳过恢复前安全备份")
    p_restore.set_defaults(func=_cmd_restore)
    p_list = sub.add_parser("list", help="列出 data/backups 下的备份")
    p_list.set_defaults(func=_cmd_list)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
