"""AI 可观测性：记录每一次 AI 参与（云端/本地/降级）的用途、耗时、护栏结果与是否被采纳。

设计目标（对应赛题「AI 的信息来源与操作过程清晰、可信、可控」）：
- 不记录用户完整原始输入与密钥，只存截断摘要；
- 任何审计写入失败只记日志，不影响主业务链路；
- 管理端可查全部调用与采纳统计，用户可查自己的调用；
- 用户删除数据时一并清理本人/本人订单的 AI 调用记录。
"""

from __future__ import annotations

import copy
import logging
import threading
import time
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import sessionmaker

from app.models import AIInvocation
from app.services.clock import local_to_utc, now_utc, shanghai_now, utc_to_local
from app.services.llm_client import normalize_usage

logger = logging.getLogger(__name__)


def _percentile(values: list[int], pct: int) -> int:
    """最近秩百分位（空列表返回 0），用于 AI 延迟/性能面板。"""
    if not values:
        return 0
    ordered = sorted(values)
    rank = max(1, min(len(ordered), int(round((pct / 100.0) * len(ordered) + 0.5)) - 1 + 1))
    return int(ordered[rank - 1])


def _clip(value: Any, limit: int) -> str:
    text = value if isinstance(value, str) else str(value if value is not None else "")
    text = " ".join(text.split())
    return text[:limit]


class AIAuditService:
    STATS_CACHE_TTL_SECONDS = 5.0

    def __init__(
        self, session_factory: sessionmaker, *, enabled: bool = True, settings=None
    ) -> None:
        self._session_factory = session_factory
        self._enabled = enabled
        self._settings = settings
        self._stats_cache: dict[str, tuple[float, dict]] = {}
        self._stats_lock = threading.Lock()

    def _price_config(self) -> tuple[bool, float, float]:
        prompt_price = float(getattr(self._settings, "ai_price_prompt_per_mtok", 0.0) or 0.0)
        completion_price = float(
            getattr(self._settings, "ai_price_completion_per_mtok", 0.0) or 0.0
        )
        return (prompt_price > 0 or completion_price > 0), prompt_price, completion_price

    def _estimate_cost(self, prompt_tokens: int, completion_tokens: int) -> float | None:
        configured, prompt_price, completion_price = self._price_config()
        if not configured:
            return None
        return round(
            (prompt_tokens * prompt_price + completion_tokens * completion_price) / 1_000_000, 6
        )

    @staticmethod
    def _row_tokens(row: AIInvocation) -> dict:
        prompt_tokens = max(0, int(getattr(row, "prompt_tokens", 0) or 0))
        completion_tokens = max(0, int(getattr(row, "completion_tokens", 0) or 0))
        total_tokens = max(
            0, int(getattr(row, "total_tokens", 0) or 0)
        ) or (prompt_tokens + completion_tokens)
        return {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
        }

    def _invalidate_stats_cache(self) -> None:
        with self._stats_lock:
            self._stats_cache.clear()

    @property
    def enabled(self) -> bool:
        return self._enabled

    def record(
        self,
        *,
        purpose: str,
        provider: str,
        model: str,
        mode: str,
        status: str = "ok",
        latency_ms: int = 0,
        user_id: str | None = None,
        order_id: int | None = None,
        input_summary: Any = "",
        output_summary: Any = "",
        checks_passed: bool | None = None,
        adopted: bool | None = None,
        detail: dict | None = None,
        usage: dict | None = None,
    ) -> int | None:
        """落一条 AI 调用记录；返回 id（失败/禁用返回 None，绝不抛出）。

        ``usage`` 为云端模型返回的 token 用量（prompt/completion/total）；缺失时按 0 记录。
        """
        if not self._enabled:
            return None
        tokens = normalize_usage(usage)
        try:
            with self._session_factory.begin() as session:
                row = AIInvocation(
                    user_id=user_id,
                    order_id=order_id,
                    purpose=str(purpose)[:64],
                    provider=str(provider)[:32],
                    model=str(model)[:96],
                    mode=str(mode)[:16],
                    status=str(status)[:16],
                    latency_ms=max(0, int(latency_ms)),
                    prompt_tokens=tokens["prompt_tokens"],
                    completion_tokens=tokens["completion_tokens"],
                    total_tokens=tokens["total_tokens"],
                    input_summary=_clip(input_summary, 320),
                    output_summary=_clip(output_summary, 320),
                    checks_passed=checks_passed,
                    adopted=adopted,
                    detail=detail or {},
                )
                session.add(row)
                session.flush()
                self._invalidate_stats_cache()
                return row.id
        except Exception:  # noqa: BLE001  # 审计失败不影响主链路
            logger.exception("记录 AI 调用审计失败（忽略）")
            return None

    @classmethod
    def _out(cls, row: AIInvocation) -> dict:
        tokens = cls._row_tokens(row)
        return {
            "id": row.id,
            "user_id": row.user_id,
            "order_id": row.order_id,
            "purpose": row.purpose,
            "provider": row.provider,
            "model": row.model,
            "mode": row.mode,
            "status": row.status,
            "latency_ms": row.latency_ms,
            "tokens": tokens,
            "input_summary": row.input_summary,
            "output_summary": row.output_summary,
            "checks_passed": row.checks_passed,
            "adopted": row.adopted,
            "detail": row.detail or {},
            "created_at_local": utc_to_local(row.created_at).strftime("%m-%d %H:%M:%S"),
        }

    def list_invocations(
        self, *, user_id: str | None = None, limit: int = 50
    ) -> dict:
        limit = max(1, min(int(limit), 200))
        with self._session_factory() as session:
            stmt = select(AIInvocation).order_by(AIInvocation.id.desc()).limit(limit)
            if user_id:
                stmt = stmt.where(AIInvocation.user_id == user_id)
            rows = list(session.scalars(stmt).all())
        return {"invocations": [self._out(row) for row in rows]}

    def count_cloud_today(self, user_id: str | None, *, now_fn=None) -> int:
        """统计某用户今日（本地日界）云端 AI 调用次数（用于成本护栏配额）。"""
        if not user_id:
            return 0
        local_now = (now_fn or shanghai_now)()
        day_start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_start_utc = local_to_utc(day_start_local)
        with self._session_factory() as session:
            count = session.scalar(
                select(func.count())
                .select_from(AIInvocation)
                .where(
                    AIInvocation.user_id == user_id,
                    AIInvocation.created_at >= day_start_utc,
                    AIInvocation.mode.in_(["cloud", "fallback"]),
                    AIInvocation.provider.notin_(["local", "rules", "page_probe"]),
                )
            )
        return int(count or 0)

    def count_cloud_tokens_today(self, user_id: str | None, *, now_fn=None) -> int:
        """统计某用户今日（本地日界）云端 AI 已消耗 token 总数（用于 token 成本配额）。"""
        if not user_id:
            return 0
        local_now = (now_fn or shanghai_now)()
        day_start_local = local_now.replace(hour=0, minute=0, second=0, microsecond=0)
        day_start_utc = local_to_utc(day_start_local)
        with self._session_factory() as session:
            total = session.scalar(
                select(func.coalesce(func.sum(AIInvocation.total_tokens), 0)).where(
                    AIInvocation.user_id == user_id,
                    AIInvocation.created_at >= day_start_utc,
                    AIInvocation.mode.in_(["cloud", "fallback"]),
                    AIInvocation.provider.notin_(["local", "rules", "page_probe"]),
                )
            )
        return int(total or 0)

    def stats(self, *, user_id: str | None = None) -> dict:
        cache_key = user_id or "*"
        now_mono = time.monotonic()
        with self._stats_lock:
            cached = self._stats_cache.get(cache_key)
            if cached is not None and now_mono - cached[0] <= self.STATS_CACHE_TTL_SECONDS:
                return copy.deepcopy(cached[1])
        with self._session_factory() as session:
            stmt = select(AIInvocation)
            if user_id:
                stmt = stmt.where(AIInvocation.user_id == user_id)
            rows = list(session.scalars(stmt).all())
        by_mode: dict[str, int] = {}
        by_purpose: dict[str, int] = {}
        by_provider: dict[str, int] = {}
        by_status: dict[str, int] = {}
        fallbacks: dict[str, int] = {}
        purpose_detail: dict[str, dict] = {}
        by_day: dict[str, dict] = {}
        adopted = 0
        checks_failed = 0
        latencies: list[int] = []
        total_prompt_tokens = 0
        total_completion_tokens = 0
        total_tokens_sum = 0
        for row in rows:
            by_mode[row.mode] = by_mode.get(row.mode, 0) + 1
            by_purpose[row.purpose] = by_purpose.get(row.purpose, 0) + 1
            by_provider[row.provider] = by_provider.get(row.provider, 0) + 1
            by_status[row.status] = by_status.get(row.status, 0) + 1
            latency = max(0, int(row.latency_ms or 0))
            latencies.append(latency)
            tokens = self._row_tokens(row)
            total_prompt_tokens += tokens["prompt_tokens"]
            total_completion_tokens += tokens["completion_tokens"]
            total_tokens_sum += tokens["total_tokens"]
            if row.mode == "fallback":
                fallbacks[row.purpose] = fallbacks.get(row.purpose, 0) + 1
            if row.adopted is True:
                adopted += 1
            if row.checks_passed is False:
                checks_failed += 1
            detail = purpose_detail.setdefault(
                row.purpose,
                {
                    "count": 0,
                    "cloud": 0,
                    "local": 0,
                    "fallback": 0,
                    "rules": 0,
                    "adopted": 0,
                    "checks_failed": 0,
                    "latencies": [],
                    "prompt_tokens": 0,
                    "completion_tokens": 0,
                    "total_tokens": 0,
                },
            )
            detail["count"] += 1
            detail[row.mode] = detail.get(row.mode, 0) + 1
            if row.adopted is True:
                detail["adopted"] += 1
            if row.checks_passed is False:
                detail["checks_failed"] += 1
            detail["latencies"].append(latency)
            detail["prompt_tokens"] += tokens["prompt_tokens"]
            detail["completion_tokens"] += tokens["completion_tokens"]
            detail["total_tokens"] += tokens["total_tokens"]
            if row.created_at is not None:
                day = utc_to_local(row.created_at).date().isoformat()
                bucket = by_day.setdefault(
                    day,
                    {
                        "date": day,
                        "total": 0,
                        "cloud": 0,
                        "local": 0,
                        "fallback": 0,
                        "checks_failed": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                    },
                )
                bucket["total"] += 1
                if row.mode in ("cloud", "local", "fallback"):
                    bucket[row.mode] += 1
                if row.checks_passed is False:
                    bucket["checks_failed"] += 1
                bucket["prompt_tokens"] += tokens["prompt_tokens"]
                bucket["completion_tokens"] += tokens["completion_tokens"]
                bucket["total_tokens"] += tokens["total_tokens"]
        for detail in purpose_detail.values():
            values = sorted(detail.pop("latencies"))
            detail["avg_latency_ms"] = round(sum(values) / len(values), 1) if values else 0.0
            detail["p95_latency_ms"] = _percentile(values, 95)
            prompt_tokens = detail.pop("prompt_tokens")
            completion_tokens = detail.pop("completion_tokens")
            total_tokens = detail.pop("total_tokens")
            detail["tokens"] = {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": total_tokens,
            }
            detail["estimated_cost_usd"] = self._estimate_cost(prompt_tokens, completion_tokens)
        sorted_latencies = sorted(latencies)
        total = len(rows)
        price_configured, prompt_price, completion_price = self._price_config()
        result = {
            "total": total,
            "by_mode": by_mode,
            "by_purpose": by_purpose,
            "by_provider": by_provider,
            "by_status": by_status,
            "adopted": adopted,
            "adoption_rate": round(adopted / total, 4) if rows else 0.0,
            "checks_failed": checks_failed,
            "checks_failed_rate": round(checks_failed / total, 4) if rows else 0.0,
            "fallbacks": fallbacks,
            "fallback_rate": round(by_mode.get("fallback", 0) / total, 4) if rows else 0.0,
            "cloud_share": round(by_mode.get("cloud", 0) / total, 4) if rows else 0.0,
            "latency_ms": {
                "avg": round(sum(latencies) / len(latencies), 1) if latencies else 0.0,
                "p50": _percentile(sorted_latencies, 50),
                "p95": _percentile(sorted_latencies, 95),
                "max": max(latencies) if latencies else 0,
            },
            "tokens": {
                "prompt_tokens": total_prompt_tokens,
                "completion_tokens": total_completion_tokens,
                "total_tokens": total_tokens_sum,
            },
            "cost": {
                "configured": bool(price_configured),
                "prompt_per_mtok": prompt_price,
                "completion_per_mtok": completion_price,
                "estimated_usd": self._estimate_cost(
                    total_prompt_tokens, total_completion_tokens
                ),
            },
            "purpose_detail": purpose_detail,
            "by_day": [by_day[day] for day in sorted(by_day)][-7:],
        }
        with self._stats_lock:
            self._stats_cache[cache_key] = (time.monotonic(), copy.deepcopy(result))
        return result

    def mark_adopted(self, invocation_id: int | None) -> None:
        """用户采纳 AI 建议时回写 adopted=True（用于采纳率统计）。"""
        if not self._enabled or not invocation_id:
            return
        try:
            with self._session_factory.begin() as session:
                row = session.get(AIInvocation, invocation_id)
                if row is not None:
                    row.adopted = True
                    self._invalidate_stats_cache()
        except Exception:  # noqa: BLE001
            logger.exception("回写 AI 采纳状态失败（忽略）")

    def delete_for_user(self, session, user_id: str, order_ids: list[int] | None = None) -> int:
        """在当前事务中清理用户及订单相关 AI 调用记录（供数据主权删除调用）。"""
        conditions = [AIInvocation.user_id == user_id]
        if order_ids:
            conditions.append(AIInvocation.order_id.in_(order_ids))
        result = session.execute(
            delete(AIInvocation)
            .where(or_(*conditions))
            .execution_options(synchronize_session=False)
        )
        self._invalidate_stats_cache()
        return int(result.rowcount or 0)


__all__ = ["AIAuditService"]
