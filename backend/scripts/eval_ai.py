"""离线 AI 评测脚本（零网络，固定脱敏用例集）。

用法（backend/ 目录）：
    python -X utf8 scripts/eval_ai.py
    python -X utf8 scripts/eval_ai.py --min-accuracy 0.9 --output data/eval_report.json

使用内存 SQLite + 规则解析器 + 本地意图模型 + 本地智能体规划器，不发起任何外部网络请求。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import Settings
from app.db import init_db
from app.runtime import build_runtime
from app.services.ai_eval import evaluate_runtime, load_eval_cases


def _build_eval_runtime():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    settings = Settings(
        database_url="sqlite://",
        deepseek_api_key=None,
        ai_vision_api_key=None,
        gaode_api_key=None,
        real_flight_enabled=False,
        background_sweeper_enabled=False,
    )
    return build_runtime(sessionmaker(bind=engine, expire_on_commit=False), settings=settings)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch offline AI evaluation")
    parser.add_argument("--min-accuracy", type=float, default=0.9)
    parser.add_argument("--output", default="", help="可选：写入完整 JSON 报告")
    args = parser.parse_args(argv)
    result = evaluate_runtime(_build_eval_runtime(), load_eval_cases())
    if args.output:
        Path(args.output).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    summary = {
        "version": result["version"],
        "total": result["total"],
        "passed": result["passed"],
        "accuracy": result["accuracy"],
        "suites": {
            name: {"passed": data["passed"], "total": data["total"], "accuracy": data["accuracy"]}
            for name, data in result["suites"].items()
        },
        "splits": {
            name: {"passed": data["passed"], "total": data["total"], "accuracy": data["accuracy"]}
            for name, data in (result.get("splits") or {}).items()
        },
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    if result["accuracy"] < float(args.min_accuracy):
        print(
            f"AI eval accuracy {result['accuracy']} < min {args.min_accuracy}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
