"""手动清理过期运行数据（巡检日志/行情快照/已结束通知 outbox）。

用法（backend/ 目录，PowerShell）：
    C:\\miniconda3\\envs\\dasai\\python.exe -X utf8 scripts\\prune_data.py --days 90 --dry-run
    C:\\miniconda3\\envs\\dasai\\python.exe -X utf8 scripts\\prune_data.py --days 90
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import get_settings  # noqa: E402
from app.db import build_engine, init_db, make_session_factory  # noqa: E402
from app.services.retention import prune_old_data  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="清理超过保留期的巡检日志/快照/outbox 记录")
    parser.add_argument("--days", type=int, default=90, help="保留天数（默认 90）")
    parser.add_argument("--dry-run", action="store_true", help="只统计不删除")
    args = parser.parse_args(argv)
    settings = get_settings()
    engine = build_engine(settings.database_url)
    try:
        init_db(engine)
        result = prune_old_data(
            make_session_factory(engine), days=args.days, dry_run=args.dry_run
        )
    finally:
        engine.dispose()
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
