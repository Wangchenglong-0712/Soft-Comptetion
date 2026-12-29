"""真实试点运营指标（只读 SQLite，零网络、零写入）。

用于真实用户测试后直接产出可复现指标：用户数、委托/决策卡确认率、支付回执、
通知通道真实投递成败、AI 调用模式、真实价格快照覆盖天数。
无真实用户数据时如实返回 0 / null，不得用演示数据冒充真实效果。

用法（backend/ 目录）：
    python -X utf8 scripts/pilot_metrics.py
    python -X utf8 scripts/pilot_metrics.py --db data/wait4you.db --output data/pilot_metrics.json
    python -X utf8 scripts/pilot_metrics.py --min-users 5   # 未达真实试点人数返回非零
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from urllib.parse import quote


def _resolve_sqlite_path(db: str | None) -> Path:
    raw = (db or os.environ.get("DATABASE_URL") or "data/wait4you.db").strip()
    if raw.startswith("sqlite:///"):
        raw = raw[len("sqlite:///") :]
    if raw in ("", ":memory:") or raw.startswith("file::memory:"):
        raise ValueError("运营指标需要真实 SQLite 文件，不支持 :memory: 数据库")
    path = Path(raw)
    if not path.is_absolute():
        candidate = Path.cwd() / path
        path = candidate if candidate.exists() else Path(__file__).resolve().parents[1] / path
    return path.resolve()


def _table_counts(conn: sqlite3.Connection, table: str, column: str) -> dict[str, int]:
    try:
        rows = conn.execute(f"SELECT {column}, COUNT(*) FROM {table} GROUP BY {column}").fetchall()
    except sqlite3.Error:
        return {}
    return {str(row[0] if row[0] is not None else "unknown"): int(row[1]) for row in rows}


def _scalar(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    try:
        value = conn.execute(sql, params).fetchone()
        return int(value[0] or 0) if value else 0
    except sqlite3.Error:
        return 0


def _ai_dominance(conn: sqlite3.Connection, orders_total: int) -> dict:
    """与 AIWatchService.dominance_stats 同口径的只读 AI 主导率（无数据返回 0）。"""
    assist_orders = 0
    touched_orders = 0
    auto_done_orders = 0
    watch_rounds_total = 0
    watch_rounds_cloud = 0
    accepted = 0
    rejected = 0
    auto_total = 0
    auto_done = 0
    try:
        assist_orders = int(
            conn.execute(
                "SELECT COUNT(*) FROM delegation_orders "
                "WHERE COALESCE(ai_autonomy, 'assist') = 'assist'"
            ).fetchone()[0]
            or 0
        )
    except sqlite3.Error:
        pass
    try:
        touched_rows = conn.execute(
            "SELECT order_id FROM ai_watch_logs WHERE order_id IS NOT NULL "
            "UNION SELECT order_id FROM ai_strategy_proposals WHERE order_id IS NOT NULL "
            "UNION SELECT order_id FROM ai_auto_actions WHERE order_id IS NOT NULL "
            "UNION SELECT order_id FROM ai_invocations WHERE order_id IS NOT NULL"
        ).fetchall()
        touched_ids = {int(r[0]) for r in touched_rows if r[0] is not None}
        if touched_ids:
            existing_ids = {
                int(r[0])
                for r in conn.execute("SELECT id FROM delegation_orders").fetchall()
                if r[0] is not None
            }
            touched_orders = len(touched_ids & existing_ids)
    except sqlite3.Error:
        touched_orders = 0
    try:
        auto_done_orders = int(
            conn.execute(
                "SELECT COUNT(DISTINCT order_id) FROM ai_auto_actions "
                "WHERE status = 'done' AND order_id IS NOT NULL"
            ).fetchone()[0]
            or 0
        )
    except sqlite3.Error:
        pass
    try:
        for (detail,) in conn.execute("SELECT detail FROM ai_watch_logs").fetchall():
            watch_rounds_total += 1
            try:
                parsed = json.loads(detail or "{}")
            except (TypeError, ValueError):
                parsed = {}
            if isinstance(parsed, dict) and str(parsed.get("mode") or "local") == "cloud":
                watch_rounds_cloud += 1
    except sqlite3.Error:
        watch_rounds_total = 0
        watch_rounds_cloud = 0
    try:
        for (status_value,) in conn.execute(
            "SELECT status FROM ai_strategy_proposals"
        ).fetchall():
            if status_value == "accepted":
                accepted += 1
            elif status_value == "rejected":
                rejected += 1
    except sqlite3.Error:
        pass
    try:
        auto_total = int(conn.execute("SELECT COUNT(*) FROM ai_auto_actions").fetchone()[0] or 0)
        auto_done = int(
            conn.execute(
                "SELECT COUNT(*) FROM ai_auto_actions WHERE status = 'done'"
            ).fetchone()[0]
            or 0
        )
    except sqlite3.Error:
        pass
    resolved = accepted + rejected
    components = {
        "watch_decision_share": round(watch_rounds_cloud / watch_rounds_total, 4)
        if watch_rounds_total
        else 0.0,
        "assist_autonomy_share": round(assist_orders / orders_total, 4)
        if orders_total
        else 0.0,
        "ai_touch_share": round(touched_orders / orders_total, 4) if orders_total else 0.0,
        "proposal_acceptance_rate": round(accepted / resolved, 4) if resolved else 0.0,
        "auto_action_coverage": round(auto_done_orders / orders_total, 4)
        if orders_total
        else 0.0,
    }
    weights = {
        "watch_decision_share": 0.35,
        "assist_autonomy_share": 0.2,
        "ai_touch_share": 0.15,
        "proposal_acceptance_rate": 0.15,
        "auto_action_coverage": 0.15,
    }
    composite = round(
        sum(components[key] * weight for key, weight in weights.items()), 4
    )
    return {
        "format": "wingwatch-ai-dominance-v1",
        "composite_rate": composite,
        "composite_percent": round(composite * 100, 1),
        "weights": weights,
        "components": components,
        "inputs": {
            "orders_total": orders_total,
            "assist_orders": assist_orders,
            "ai_touched_orders": touched_orders,
            "auto_action_covered_orders": auto_done_orders,
            "watch_rounds_total": watch_rounds_total,
            "watch_rounds_cloud": watch_rounds_cloud,
            "strategy_proposals_accepted": accepted,
            "strategy_proposals_rejected": rejected,
            "auto_actions_total": auto_total,
            "auto_actions_done": auto_done,
        },
        "note": "内部工程口径（AI 主导率），只读数据库真实记录；无数据时如实返回 0，不代表真实用户效果或外部基准",
    }


def collect_metrics(db_path: Path) -> dict:
    conn = sqlite3.connect(
        f"file:{quote(str(db_path), safe='/')}?mode=ro", uri=True
    )
    try:
        conn.row_factory = sqlite3.Row
        users_total = _scalar(conn, "SELECT COUNT(*) FROM users")
        orders_by_status = _table_counts(conn, "delegation_orders", "status")
        orders_total = sum(orders_by_status.values())
        users_with_orders = _scalar(
            conn, "SELECT COUNT(DISTINCT user_id) FROM delegation_orders"
        )
        cards_by_status = _table_counts(conn, "decision_cards", "status")
        decided = sum(
            int(cards_by_status.get(key, 0))
            for key in ("confirmed", "rejected", "expired")
        )
        confirmed = int(cards_by_status.get("confirmed", 0))
        rejected = int(cards_by_status.get("rejected", 0))
        decisions_accept = confirmed + rejected
        channel_by_ok = _table_counts(conn, "notification_channel_events", "ok")
        channel_by_name = _table_counts(conn, "notification_channel_events", "channel")
        deliveries_by_status = _table_counts(conn, "notification_deliveries", "status")
        ai_by_mode = _table_counts(conn, "ai_invocations", "mode")
        ai_total = sum(ai_by_mode.values())
        ai_adopted = _scalar(conn, "SELECT COUNT(*) FROM ai_invocations WHERE adopted = 1")
        ai_prompt_tokens = _scalar(
            conn, "SELECT COALESCE(SUM(prompt_tokens), 0) FROM ai_invocations"
        )
        ai_completion_tokens = _scalar(
            conn, "SELECT COALESCE(SUM(completion_tokens), 0) FROM ai_invocations"
        )
        ai_total_tokens = _scalar(
            conn, "SELECT COALESCE(SUM(total_tokens), 0) FROM ai_invocations"
        )
        paid_total = 0
        paid_quantity = 0
        try:
            for row in conn.execute(
                "SELECT detail FROM receipts WHERE action = 'payment_confirmed'"
            ).fetchall():
                try:
                    detail = json.loads(row[0] or "{}")
                except (TypeError, ValueError):
                    continue
                if not isinstance(detail, dict):
                    continue
                quantity = detail.get("quantity")
                if isinstance(quantity, (int, float)) and not isinstance(quantity, bool):
                    paid_quantity += max(0, int(quantity))
                paid = detail.get("paid_amount")
                if paid is None:
                    paid = detail.get("total_price")
                if isinstance(paid, (int, float)) and not isinstance(paid, bool):
                    paid_total += max(0, int(paid))
        except sqlite3.Error:
            pass
        snapshot_rows = _scalar(conn, "SELECT COUNT(*) FROM flight_price_snapshots")
        snapshot_days = _scalar(
            conn,
            "SELECT COUNT(DISTINCT substr(checked_at, 1, 10)) FROM flight_price_snapshots",
        )
        offer_rows = _scalar(conn, "SELECT COUNT(*) FROM flight_offer_snapshots")
        payment_confirmed = _scalar(
            conn,
            "SELECT COUNT(*) FROM receipts WHERE action = 'payment_confirmed'",
        )
        total_notification_events = sum(int(v) for v in channel_by_ok.values())
        channel_ok = int(channel_by_ok.get("1", channel_by_ok.get("true", 0)))
        ai_dominance = _ai_dominance(conn, orders_total)
    finally:
        conn.close()

    prompt_price = float(os.environ.get("AI_PRICE_PROMPT_PER_MTOK") or 0.0)
    completion_price = float(os.environ.get("AI_PRICE_COMPLETION_PER_MTOK") or 0.0)
    cost_configured = prompt_price > 0 or completion_price > 0
    estimated_cost = (
        round(
            (ai_prompt_tokens * prompt_price + ai_completion_tokens * completion_price)
            / 1_000_000,
            6,
        )
        if cost_configured
        else None
    )

    return {
        "database": str(db_path),
        "real_users": {
            "users_total": users_total,
            "users_with_orders": users_with_orders,
            "orders_total": orders_total,
            "orders_by_status": orders_by_status,
            "first_order_completion_note": (
                "首次建单耗时需真实用户测试记录（本脚本仅读取库内事实，不推断耗时中位数）"
            ),
        },
        "decision_cards": {
            "by_status": cards_by_status,
            "confirmed": confirmed,
            "rejected": rejected,
            "decided_confirmed_or_rejected": decisions_accept,
            "confirmation_rate": round(confirmed / decisions_accept, 4)
            if decisions_accept
            else None,
            "total_decided_including_expired": decided,
        },
        "notifications": {
            "channel_events_total": total_notification_events,
            "channel_ok": channel_ok,
            "channel_fail": total_notification_events - channel_ok,
            "channel_success_rate": round(channel_ok / total_notification_events, 4)
            if total_notification_events
            else None,
            "by_channel_events": channel_by_name,
            "outbox_deliveries_by_status": deliveries_by_status,
        },
        "ai": {
            "total_invocations": ai_total,
            "by_mode": ai_by_mode,
            "adopted": ai_adopted,
            "adoption_rate": round(ai_adopted / ai_total, 4) if ai_total else None,
            "tokens": {
                "prompt_tokens": ai_prompt_tokens,
                "completion_tokens": ai_completion_tokens,
                "total_tokens": ai_total_tokens,
            },
            "cost_pricing_configured": cost_configured,
            "estimated_cost_usd": estimated_cost,
            "cost_note": (
                "未配置 AI_PRICE_PROMPT_PER_MTOK / AI_PRICE_COMPLETION_PER_MTOK 时只统计 token，不估算金额"
            ),
        },
        "ai_dominance": ai_dominance,
        "real_price_history": {
            "price_snapshot_rows": snapshot_rows,
            "price_snapshot_days": snapshot_days,
            "offer_snapshot_rows": offer_rows,
            "payment_confirmed_receipts": payment_confirmed,
            "paid_total": paid_total,
            "paid_quantity": paid_quantity,
            "savings_note": (
                "节省金额口径见 GET /api/me/wait-recap 或主库脚本；本脚本只汇总实付金额与张数，不编造参考价"
            ),
        },
        "honest_note": (
            "本报告只统计真实数据库记录；演示数据或离线构造用例不计入真实用户/回测效果。"
            "确认为真实试点环境后再引用这些指标。"
        ),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch pilot operational metrics (read-only)")
    parser.add_argument("--db", default="", help="SQLite 文件或 sqlite:/// URL")
    parser.add_argument("--output", default="", help="可选：写入 JSON 文件")
    parser.add_argument("--min-users", type=int, default=0, help="最少真实用户数门禁（默认关闭）")
    parser.add_argument(
        "--min-confirmation-rate", type=float, default=0.0, help="确认率门禁（默认关闭）"
    )
    args = parser.parse_args(argv)
    try:
        path = _resolve_sqlite_path(args.db or None)
        if not path.is_file():
            raise FileNotFoundError(f"数据库文件不存在: {path}")
    except (FileNotFoundError, ValueError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 2
    payload = collect_metrics(path)
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    if args.min_users > 0 and payload["real_users"]["users_with_orders"] < args.min_users:
        print(
            f"pilot users_with_orders={payload['real_users']['users_with_orders']} < min {args.min_users}",
            file=sys.stderr,
        )
        return 1
    rate = payload["decision_cards"]["confirmation_rate"]
    if args.min_confirmation_rate > 0 and (rate is None or rate < args.min_confirmation_rate):
        print(
            f"pilot confirmation_rate={rate} < min {args.min_confirmation_rate}",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
