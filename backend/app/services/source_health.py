"""数据源健康度与熔断器（W3 创新点 15）。

状态机：
- closed（正常）：记录成功/失败/延迟；连续失败 ≥ 阈值，或滑动窗口失败率超阈值 → open；
- open（熔断）：暂停真实巡检，按巡检周期退避 1×/2×/4×（上限可配）；
- half_open（半开）：到期后只放行 1 次试探（互斥，防并发试探）；
  成功 → 恢复 closed 并重置退避；失败 → 回 open 并按 2× 继续退避。

所有依赖注入（session_factory / now_fn / on_alert）均可替换，测试用 FakeClock 零网络。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import create_engine, delete, select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.enums import SourceCircuitState
from app.models import SourceHealth
from app.services.clock import now_utc, utc_to_local

logger = logging.getLogger(__name__)

CLOSED = SourceCircuitState.CLOSED.value
OPEN = SourceCircuitState.OPEN.value
HALF_OPEN = SourceCircuitState.HALF_OPEN.value


@dataclass(frozen=True)
class CircuitDecision:
    """一次巡检/查询前的熔断闸门判定。"""

    allowed: bool
    state: str
    probe: bool = False
    retry_after_seconds: float = 0.0


class SourceHealthTracker:
    """按数据源维护健康度与熔断状态（SQLite 持久化，线程安全）。"""

    def __init__(
        self,
        session_factory: sessionmaker | None = None,
        *,
        source: str = "flyai",
        now_fn: Callable[[], datetime] | None = None,
        failure_threshold: int = 3,
        failure_rate_threshold: float = 0.5,
        window_size: int = 10,
        window_min_samples: int = 4,
        base_cooldown_seconds: float = 60.0,
        max_backoff_factor: float = 4.0,
        on_alert: Callable[[dict], None] | None = None,
    ) -> None:
        if session_factory is None:
            engine = create_engine(
                "sqlite://",
                connect_args={"check_same_thread": False},
                poolclass=StaticPool,
            )
            SourceHealth.__table__.create(engine)
            session_factory = sessionmaker(bind=engine, expire_on_commit=False)
        self._session_factory = session_factory
        self._source = source
        self._now_fn = now_fn or now_utc
        self._failure_threshold = max(1, int(failure_threshold))
        self._failure_rate_threshold = float(failure_rate_threshold)
        self._window_size = max(1, int(window_size))
        self._window_min_samples = max(1, int(window_min_samples))
        self._base_cooldown = max(0.0, float(base_cooldown_seconds))
        self._max_backoff = max(1.0, float(max_backoff_factor))
        self._on_alert = on_alert
        self._lock = threading.RLock()
        # 半开态“试探中”互斥标记（进程内）；记录成功/失败后释放
        self._probe_in_flight: set[str] = set()

    # ---- 只读查询 ----

    @property
    def source(self) -> str:
        return self._source

    def status(self, source: str | None = None) -> dict:
        """返回某数据源当前健康快照（必要时把到期 open 推进为 half_open）。"""
        src = source or self._source
        with self._lock:
            now = self._now_fn()
            with self._session_factory.begin() as session:
                row = self._ensure_row(session, src)
                self._expire_to_half_open(row, now)
                return self._to_dict(row, now)

    def list_statuses(self, *, include: Iterable[str] = ()) -> list[dict]:
        """列出全部已登记数据源（至少包含默认数据源）。"""
        with self._lock:
            now = self._now_fn()
            with self._session_factory.begin() as session:
                self._ensure_row(session, self._source)
                for name in include:
                    if name:
                        self._ensure_row(session, name)
                rows = session.scalars(select(SourceHealth).order_by(SourceHealth.source)).all()
                for row in rows:
                    self._expire_to_half_open(row, now)
                return [self._to_dict(row, now) for row in rows]

    # ---- 熔断闸门 ----

    def allow_request(self, source: str | None = None) -> CircuitDecision:
        """查询前调用：closed 放行；open 拒绝；half_open 只放行一个并发试探。"""
        src = source or self._source
        with self._lock:
            now = self._now_fn()
            with self._session_factory.begin() as session:
                row = self._ensure_row(session, src)
                self._expire_to_half_open(row, now)
                state = row.state
                if state == CLOSED:
                    return CircuitDecision(allowed=True, state=CLOSED)
                if state == OPEN:
                    retry_after = 0.0
                    if row.next_probe_at is not None:
                        retry_after = max(0.0, (row.next_probe_at - now).total_seconds())
                    return CircuitDecision(
                        allowed=False, state=OPEN, retry_after_seconds=retry_after
                    )
                # half_open：只允许一个试探，其余并发请求被拒绝
                if src in self._probe_in_flight:
                    return CircuitDecision(allowed=False, state=HALF_OPEN)
                self._probe_in_flight.add(src)
                return CircuitDecision(allowed=True, state=HALF_OPEN, probe=True)

    # ---- 记录调用结果 ----

    def record_success(self, source: str | None = None, *, latency_ms: float = 0.0) -> dict:
        """记录一次成功调用；half_open 或异常状态下成功会恢复 closed 并重置退避。"""
        src = source or self._source
        event: dict | None = None
        with self._lock:
            now = self._now_fn()
            with self._session_factory.begin() as session:
                row = self._ensure_row(session, src)
                previous = row.state
                self._probe_in_flight.discard(src)
                recovered = previous != CLOSED
                row.last_success_at = now
                row.consecutive_failures = 0
                row.backoff_factor = 1.0
                row.opened_at = None
                row.next_probe_at = None
                row.state = CLOSED
                if recovered:
                    # 恢复后重置滑动窗口，避免旧失败样本立刻再次误触发熔断
                    row.recent_calls = []
                self._append_call(row, ok=True, at=now, latency_ms=latency_ms)
                row.sample_count = int(row.sample_count or 0) + 1
                row.updated_at = now
                snapshot = self._to_dict(row, now)
                if recovered:
                    event = self._alert_event("recovered", row.source, snapshot, now)
            self._emit(event)
        return snapshot

    def record_failure(
        self,
        source: str | None = None,
        *,
        error: str = "",
        latency_ms: float = 0.0,
    ) -> dict:
        """记录一次失败调用；满足阈值转 open，half_open 失败直接回 open 并加倍退避。"""
        src = source or self._source
        event: dict | None = None
        with self._lock:
            now = self._now_fn()
            with self._session_factory.begin() as session:
                row = self._ensure_row(session, src)
                previous = row.state
                self._probe_in_flight.discard(src)
                row.last_failure_at = now
                row.consecutive_failures = int(row.consecutive_failures or 0) + 1
                row.last_error = (str(error).strip() or "unknown error")[:500]
                self._append_call(row, ok=False, at=now, latency_ms=latency_ms)
                row.sample_count = int(row.sample_count or 0) + 1
                recent = list(row.recent_calls or [])
                window_samples = len(recent)
                window_failures = sum(1 for item in recent if not item.get("ok"))
                failure_rate = window_failures / window_samples if window_samples else 0.0

                if previous == HALF_OPEN:
                    row.backoff_factor = min(
                        max(float(row.backoff_factor or 1.0) * 2.0, 2.0), self._max_backoff
                    )
                    self._open(row, now)
                    event = self._alert_event("reopened", row.source, None, now)
                elif previous == CLOSED:
                    consecutive_open = row.consecutive_failures >= self._failure_threshold
                    rate_open = (
                        window_samples >= self._window_min_samples
                        and failure_rate > self._failure_rate_threshold
                    )
                    if consecutive_open or rate_open:
                        row.backoff_factor = 1.0
                        self._open(row, now)
                        event = self._alert_event("opened", row.source, None, now)
                    else:
                        row.updated_at = now
                else:  # 已经是 open（例如测试直接连续 record_failure）：保持 open，不额外加倍
                    row.updated_at = now
                snapshot = self._to_dict(row, now)
                if event is not None:
                    event["health"] = snapshot
            self._emit(event)
        return snapshot

    # ---- 重置（演示重置用） ----

    def reset(self, source: str | None = None) -> None:
        with self._lock:
            with self._session_factory.begin() as session:
                stmt = delete(SourceHealth)
                if source:
                    stmt = stmt.where(SourceHealth.source == source)
                    self._probe_in_flight.discard(source)
                else:
                    self._probe_in_flight.clear()
                session.execute(stmt.execution_options(synchronize_session=False))

    # ---- 内部工具 ----

    def _ensure_row(self, session: Session, source: str) -> SourceHealth:
        row = session.get(SourceHealth, source)
        if row is None:
            now = self._now_fn()
            row = SourceHealth(
                source=source,
                state=CLOSED,
                consecutive_failures=0,
                avg_latency_ms=0.0,
                sample_count=0,
                recent_calls=[],
                backoff_factor=1.0,
                updated_at=now,
            )
            session.add(row)
            session.flush()
        return row

    def _open(self, row: SourceHealth, now: datetime) -> None:
        factor = max(1.0, float(row.backoff_factor or 1.0))
        row.backoff_factor = factor
        row.state = OPEN
        row.opened_at = now
        row.next_probe_at = now + timedelta(seconds=self._base_cooldown * factor)
        row.updated_at = now

    def _expire_to_half_open(self, row: SourceHealth, now: datetime) -> bool:
        if (
            row.state == OPEN
            and row.next_probe_at is not None
            and now >= row.next_probe_at
        ):
            row.state = HALF_OPEN
            row.updated_at = now
            return True
        return False

    def _append_call(
        self, row: SourceHealth, *, ok: bool, at: datetime, latency_ms: float
    ) -> None:
        latency = max(0.0, float(latency_ms or 0.0))
        recent = list(row.recent_calls or [])
        recent.append(
            {"ok": bool(ok), "at": at.isoformat(timespec="seconds"), "latency_ms": round(latency, 2)}
        )
        if len(recent) > self._window_size:
            recent = recent[-self._window_size :]
        row.recent_calls = recent
        row.avg_latency_ms = round(
            sum(float(item.get("latency_ms") or 0.0) for item in recent) / len(recent), 2
        )

    def _to_dict(self, row: SourceHealth, now: datetime) -> dict:
        recent = list(row.recent_calls or [])
        window_samples = len(recent)
        window_failures = sum(1 for item in recent if not item.get("ok"))
        failure_rate = round(window_failures / window_samples, 4) if window_samples else 0.0
        retry_after = 0.0
        if row.state == OPEN and row.next_probe_at is not None:
            retry_after = max(0.0, (row.next_probe_at - now).total_seconds())
        return {
            "source": row.source,
            "state": row.state,
            "healthy": row.state == CLOSED and int(row.consecutive_failures or 0) == 0,
            "last_success_at": _iso(row.last_success_at),
            "last_success_at_local": _local(row.last_success_at),
            "last_failure_at": _iso(row.last_failure_at),
            "last_failure_at_local": _local(row.last_failure_at),
            "consecutive_failures": int(row.consecutive_failures or 0),
            "last_error": row.last_error,
            "avg_latency_ms": round(float(row.avg_latency_ms or 0.0), 2),
            "sample_count": int(row.sample_count or 0),
            "state_changed_at": _iso(row.opened_at),
            "opened_at": _iso(row.opened_at),
            "next_probe_at": _iso(row.next_probe_at),
            "next_probe_at_local": _local(row.next_probe_at),
            "retry_after_seconds": round(retry_after, 1),
            "backoff_factor": float(row.backoff_factor or 1.0),
            "max_backoff_factor": self._max_backoff,
            "cooldown_seconds": round(self._base_cooldown * float(row.backoff_factor or 1.0), 1),
            "base_cooldown_seconds": self._base_cooldown,
            "failure_threshold": self._failure_threshold,
            "failure_rate_threshold": self._failure_rate_threshold,
            "window_size": self._window_size,
            "window_min_samples": self._window_min_samples,
            "window_samples": window_samples,
            "window_failures": window_failures,
            "failure_rate": failure_rate,
            "probe_in_flight": row.source in self._probe_in_flight,
            "updated_at": _iso(row.updated_at),
            "updated_at_local": _local(row.updated_at),
        }

    def _alert_event(
        self, event_name: str, source: str, snapshot: dict | None, now: datetime
    ) -> dict:
        return {
            "type": "source_health",
            "event": event_name,
            "source": source,
            "occurred_at": _iso(now),
            "message": _alert_message(event_name, source, snapshot),
            "health": snapshot,
        }

    def _emit(self, event: dict | None) -> None:
        """在锁外触发告警回调；告警失败绝不影响健康记录主链路。"""
        if event is None or self._on_alert is None:
            return
        try:
            self._on_alert(event)
        except Exception:  # noqa: BLE001
            logger.exception("数据源健康度告警回调异常（忽略）")


def _alert_message(event_name: str, source: str, snapshot: dict | None) -> str:
    label = {"opened": "触发熔断", "reopened": "试探失败，继续熔断", "recovered": "已恢复"}.get(
        event_name, event_name
    )
    if snapshot is None:
        return f"数据源 {source} {label}"
    bits = [f"数据源 {source} {label}"]
    if snapshot.get("last_error"):
        bits.append(f"最近错误：{snapshot['last_error']}")
    if snapshot.get("state") == OPEN:
        bits.append(f"退避 {snapshot.get('backoff_factor')}×（{snapshot.get('retry_after_seconds')} 秒后可试探）")
    return "；".join(bits)


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _local(value: datetime | None) -> str | None:
    if value is None:
        return None
    try:
        return utc_to_local(value).strftime("%m-%d %H:%M:%S")
    except Exception:  # noqa: BLE001  # 极端非法时间不阻塞健康面板
        return None
