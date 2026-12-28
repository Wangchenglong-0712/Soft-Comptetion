"""基于真实价格快照的时机预测回测报告（只读、零网络）。

用途：
- 直接读取生产/本地 SQLite 数据库，对每个机票委托复用 ``PriceForecastService`` 的
  历史回测结果（walk-forward 方向准确率、Brier、误差与校准分箱）并汇总；
- 如实输出样本不足的委托，不把“没有数据”包装成“预测准确”；
- 为答辩/上线评审提供可复现的真实数据证据，而不是只看离线构造用例。

用法（backend/ 目录）：
    python -X utf8 scripts/forecast_backtest_report.py
    python -X utf8 scripts/forecast_backtest_report.py --db data/wait4you.db --history-days 30
    python -X utf8 scripts/forecast_backtest_report.py --output data/forecast_backtest.json
    python -X utf8 scripts/forecast_backtest_report.py --min-sufficient 1

说明：
- 脚本以 SQLite 只读模式打开（``mode=ro``），不会写库、不会调用云端模型、不会修改任何订单；
- 预测模型为本地统计学习（线性趋势回归 + 历史分位 + 波动率 + 概率收缩校准），不是大模型；
- 回测结果仅作历史误差参考，不构成价格保证。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.parse import quote

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from sqlalchemy import create_engine, select  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.enums import OrderCategory  # noqa: E402
from app.models import DelegationOrder  # noqa: E402
from app.services.clock import now_utc  # noqa: E402
from app.services.price_forecast import PriceForecastService  # noqa: E402


def resolve_sqlite_path(db: str | None) -> Path:
    """解析 SQLite 文件路径：支持显式路径、sqlite:/// URL 与环境变量 DATABASE_URL。"""
    raw = (db or os.environ.get("DATABASE_URL") or "data/wait4you.db").strip()
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :]
        raw = raw.split("?", 1)[0]
    if raw in ("", ":memory:") or raw.startswith("file::memory:"):
        raise ValueError("回测报告需要真实 SQLite 文件，不支持 :memory: 数据库")
    path = Path(raw)
    if not path.is_absolute():
        candidate = Path.cwd() / path
        if candidate.exists():
            path = candidate
        else:
            path = BACKEND_ROOT / path
    return path.resolve()


def _weighted_metric(sufficient: list[dict], key: str) -> float | None:
    pairs: list[tuple[float, float]] = []
    for report in sufficient:
        backtest = report.get("backtest") or {}
        value = backtest.get(key)
        if value is None:
            continue
        weight = float(backtest.get("evaluated_days") or 1.0)
        pairs.append((float(value), max(weight, 1.0)))
    total_weight = sum(weight for _, weight in pairs)
    if not pairs or total_weight <= 0:
        return None
    return round(sum(value * weight for value, weight in pairs) / total_weight, 4)


def _merged_calibration_bins(sufficient: list[dict]) -> list[dict]:
    buckets: dict[str, dict[str, float]] = {}
    for report in sufficient:
        bins = (report.get("calibration") or {}).get("bins") or []
        for bucket in bins:
            label = str(bucket.get("bin") or "")
            count = float(bucket.get("count") or 0)
            if not label or count <= 0:
                continue
            entry = buckets.setdefault(
                label,
                {"bin": label, "count": 0.0, "predicted_sum": 0.0, "actual_sum": 0.0},
            )
            entry["count"] += count
            entry["predicted_sum"] += count * float(bucket.get("predicted_up_rate") or 0.0)
            entry["actual_sum"] += count * float(bucket.get("actual_up_rate") or 0.0)
    merged: list[dict] = []
    for entry in buckets.values():
        count = entry["count"]
        merged.append(
            {
                "bin": entry["bin"],
                "count": int(count),
                "predicted_up_rate": round(entry["predicted_sum"] / count, 3),
                "actual_up_rate": round(entry["actual_sum"] / count, 3),
            }
        )
    return sorted(merged, key=lambda item: int(str(item["bin"]).split("-", 1)[0]))


def summarize_reports(reports: list[dict]) -> dict:
    """汇总多份预测报告；只有样本充足的委托进入加权指标，样本不足单独计数。"""
    sufficient = [report for report in reports if report.get("sufficient_data")]
    insufficient = [report for report in reports if not report.get("sufficient_data")]
    backtest_days = sum(
        int((report.get("backtest") or {}).get("evaluated_days") or 0) for report in sufficient
    )
    return {
        "orders_total": len(reports),
        "orders_sufficient": len(sufficient),
        "orders_insufficient": len(insufficient),
        "samples_total": sum(int(report.get("sample_count") or 0) for report in reports),
        "backtest_days_total": backtest_days,
        "weighted_direction_accuracy": _weighted_metric(sufficient, "direction_accuracy"),
        "weighted_mae": _weighted_metric(sufficient, "mae"),
        "weighted_naive_mae": _weighted_metric(sufficient, "naive_mae"),
        "weighted_mae_skill_vs_naive": _weighted_metric(sufficient, "mae_skill_vs_naive"),
        "weighted_mape_pct": _weighted_metric(sufficient, "mape_pct"),
        "weighted_brier_score": _weighted_metric(sufficient, "brier_score"),
        "calibration_bins": _merged_calibration_bins(sufficient),
        "honest_note": (
            "基于真实历史快照的本地统计回测，不构成价格保证；"
            "样本不足的委托不进入准确率加权，避免用少量样本宣称预测效果；"
            "已同时汇总 naive 持平基线误差与相对基线增益（无增益应如实写明）。"
        ),
    }


def collect_reports(
    db: str | None = None,
    *,
    history_days: int = 30,
    now_fn=None,
) -> tuple[Path, list[dict]]:
    path = resolve_sqlite_path(db)
    if not path.is_file():
        raise FileNotFoundError(f"数据库文件不存在: {path}")
    engine = create_engine(
        f"sqlite:///file:{quote(str(path), safe='/')}?mode=ro&uri=true",
        connect_args={"check_same_thread": False},
    )
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)
    with session_factory() as session:
        order_ids = list(
            session.scalars(
                select(DelegationOrder.id)
                .where(DelegationOrder.category == OrderCategory.FLIGHT)
                .order_by(DelegationOrder.id)
            ).all()
        )
    service = PriceForecastService(
        session_factory,
        history_days=history_days,
        now_fn=now_fn or now_utc,
    )
    reports: list[dict] = []
    for order_id in order_ids:
        try:
            report = service.build_forecast(order_id)
        except Exception as exc:  # noqa: BLE001  # 单个委托失败不影响其余回测
            reports.append(
                {
                    "order_id": order_id,
                    "sufficient_data": False,
                    "sample_count": 0,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            )
            continue
        calibration = report.get("calibration") or {}
        reports.append(
            {
                "order_id": report.get("order_id"),
                "route": report.get("route"),
                "sufficient_data": bool(report.get("sufficient_data")),
                "sample_count": int(report.get("sample_count") or 0),
                "days_span": report.get("days_span"),
                "current_price": report.get("current_price"),
                "probability_percent": report.get("probability_percent"),
                "recommendation": report.get("recommendation"),
                "recommendation_label": report.get("recommendation_label"),
                "narrative": report.get("narrative"),
                "model": report.get("model"),
                "backtest": report.get("backtest") or {},
                "calibration": {
                    "direction_accuracy": calibration.get("direction_accuracy"),
                    "brier_score": calibration.get("brier_score"),
                    "bins": calibration.get("bins") or [],
                },
            }
        )
    engine.dispose()
    return path, reports


def build_payload(reports: list[dict], *, path: Path, history_days: int) -> dict:
    return {
        "generated_at_utc": now_utc().isoformat(),
        "database": str(path),
        "history_days": int(history_days),
        "model_note": "local-linear-calibrated-v2（统计学习，不是大模型）",
        "summary": summarize_reports(reports),
        "orders": reports,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch forecast backtest report (read-only)")
    parser.add_argument("--db", default="", help="SQLite 文件或 sqlite:/// URL；默认 DATABASE_URL 或 data/wait4you.db")
    parser.add_argument("--history-days", type=int, default=30)
    parser.add_argument("--output", default="", help="可选：写入完整 JSON 报告")
    parser.add_argument(
        "--min-sufficient",
        type=int,
        default=0,
        help="可选门禁：样本充足委托数低于该值时返回非零退出码（默认 0 不启用）",
    )
    args = parser.parse_args(argv)
    try:
        path, reports = collect_reports(args.db or None, history_days=max(7, args.history_days))
    except (FileNotFoundError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    payload = build_payload(reports, path=path, history_days=max(7, args.history_days))
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    summary = payload["summary"]
    if args.min_sufficient > 0 and summary["orders_sufficient"] < args.min_sufficient:
        print(
            f"forecast backtest sufficient orders {summary['orders_sufficient']} < min {args.min_sufficient}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
