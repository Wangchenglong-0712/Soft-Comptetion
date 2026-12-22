"""数据库迁移命令行（conda dasai 环境，backend/ 目录）：

    python -X utf8 -m app.migrate status   # 查看已应用版本/待执行迁移（JSON）
    python -X utf8 -m app.migrate upgrade  # 建表 + 应用全部待执行迁移
    python -X utf8 -m app.migrate check    # 有待执行迁移时退出码 1（CI/部署前校验）
    python -X utf8 -m app.migrate rollback --to 0015_offer_duration_columns --yes
        # 回滚到指定版本（会删除后续迁移新增的表/列，执行前请先用 backup_db.py 备份）
"""

from __future__ import annotations

import argparse
import json
import sys

from app.config import get_settings
from app.db import build_engine, init_db
from app.migrations import (
    LATEST_VERSION,
    MIGRATIONS,
    applied_versions,
    current_schema_version,
    rollback_migrations,
)


def _status_payload(engine) -> dict:
    applied = applied_versions(engine)
    pending = [m.version for m in MIGRATIONS if m.version not in set(applied)]
    return {
        "current_version": current_schema_version(engine),
        "latest_version": LATEST_VERSION,
        "applied": applied,
        "pending": pending,
        "up_to_date": not pending,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.migrate", description="wingwatch DB migrations")
    parser.add_argument("command", choices=("status", "upgrade", "check", "rollback"))
    parser.add_argument("--to", default="", help="rollback 目标版本（保留该版本本身）")
    parser.add_argument("--yes", action="store_true", help="确认执行回滚（可能丢失列数据）")
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = build_engine(settings.database_url)
    try:
        if args.command == "upgrade":
            init_db(engine)
        elif args.command == "rollback":
            if not args.to:
                print("rollback 需要 --to <version>", file=sys.stderr)
                return 2
            if not args.yes:
                print("回滚可能删除迁移新增的表/列，请确认并传入 --yes（先备份数据库）", file=sys.stderr)
                return 2
            try:
                rolled_back = rollback_migrations(engine, args.to)
            except ValueError as exc:
                print(str(exc), file=sys.stderr)
                return 2
            payload = {"rolled_back": rolled_back, **_status_payload(engine)}
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return 0
        payload = _status_payload(engine)
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        if args.command == "check":
            return 0 if payload["up_to_date"] else 1
        return 0
    finally:
        engine.dispose()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
