"""导出真实用户提案反馈并可选重放回流评测集（脱敏；不新增依赖）。

用法（backend/ 目录）：
    python -X utf8 scripts/export_ai_feedback.py
    python -X utf8 scripts/export_ai_feedback.py --output data/ai_feedback/feedback.json --eval-out data/ai_feedback/eval_feedback.json --replay
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.db import build_engine, init_db, make_session_factory  # noqa: E402
from app.runtime import build_runtime  # noqa: E402
from app.services.ai_eval import evaluate_runtime  # noqa: E402
from app.services.ai_feedback import collect_ai_feedback, write_feedback_outputs  # noqa: E402


def _connection_factory(settings: Settings):
    engine = build_engine(settings.database_url)
    init_db(engine)
    session_factory = make_session_factory(engine)
    return engine, session_factory


def _eval_settings(database_url: str) -> Settings:
    return Settings(
        database_url=database_url,
        deepseek_api_key=None,
        ai_vision_api_key=None,
        gaode_api_key=None,
        real_flight_enabled=False,
        background_sweeper_enabled=False,
        public_data_enabled=False,
        quiet_hours_start=None,
        quiet_hours_end=None,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch AI proposal feedback export")
    parser.add_argument("--database-url", default="", help="可选：覆盖数据库地址")
    parser.add_argument("--limit", type=int, default=200)
    parser.add_argument(
        "--output",
        default="data/ai_feedback/feedback_report.json",
        help="脱敏反馈报告输出 JSON 路径",
    )
    parser.add_argument(
        "--eval-out",
        default="",
        help="可选：输出可重放的脱敏评测集 JSON（agent 用例）",
    )
    parser.add_argument("--replay", action="store_true", help="在临时内存库重放生成的用例")
    parser.add_argument("--min-replay-accuracy", type=float, default=0.9)
    args = parser.parse_args(argv)

    if args.database_url:
        base_settings = Settings(database_url=args.database_url)
    else:
        from app.config import get_settings

        base_settings = get_settings()
    engine, session_factory = _connection_factory(base_settings)
    try:
        runtime = build_runtime(
            session_factory,
            settings=Settings(
                database_url=args.database_url or base_settings.database_url,
                deepseek_api_key=None,
                ai_vision_api_key=None,
                gaode_api_key=None,
                real_flight_enabled=False,
                background_sweeper_enabled=False,
                public_data_enabled=False,
                quiet_hours_start=None,
                quiet_hours_end=None,
            ),
        )
        report = collect_ai_feedback(session_factory, limit=args.limit)
    finally:
        engine.dispose()

    output_path = Path(args.output) if args.output else None
    eval_path = Path(args.eval_out) if args.eval_out else None
    written = write_feedback_outputs(report, output_path=output_path, eval_output_path=eval_path)

    replay = None
    exit_code = 0
    if args.replay:
        if not report.get("agent_cases"):
            replay = {"total": 0, "passed": 0, "accuracy": 1.0, "skipped": True}
        else:
            replay_engine = build_engine("sqlite://")
            try:
                init_db(replay_engine)
                replay_runtime = build_runtime(
                    make_session_factory(replay_engine), settings=_eval_settings("sqlite://")
                )
                result = evaluate_runtime(
                    replay_runtime,
                    {"version": "feedback-replay", "agent": report["agent_cases"]},
                )
                replay = {
                    "total": result["total"],
                    "passed": result["passed"],
                    "accuracy": result["accuracy"],
                }
            finally:
                replay_engine.dispose()
        if replay["total"] and replay["accuracy"] < float(args.min_replay_accuracy):
            exit_code = 1

    summary = {
        "version": report["version"],
        "summary": report["summary"],
        "written": written,
        "replay": replay,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
