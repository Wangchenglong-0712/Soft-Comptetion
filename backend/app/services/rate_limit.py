"""限流器：默认进程内滑动窗口；可选 database 后端（SQLite 共享，支持跨进程/多实例）。

- backend="memory"：线程安全内存滑动窗口（单进程最快）；
- backend="database"：事件表 rate_limit_events，按 (bucket_key, ts) 索引，
  每次 allow 在事务内清理过期事件、计数并插入，多进程共享同一数据库文件时同样生效；
- 超限返回 False，由调用方返回 429（带 Retry-After）。
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from collections.abc import Callable

from sqlalchemy import delete, func, select
from sqlalchemy.orm import sessionmaker

from app.models import RateLimitEvent


class RateLimiter:
    def __init__(
        self,
        clock: Callable[[], float] | None = None,
        *,
        session_factory: sessionmaker | None = None,
        backend: str = "memory",
    ) -> None:
        self._backend = "database" if backend == "database" and session_factory is not None else "memory"
        self._clock = clock or (time.time if self._backend == "database" else time.monotonic)
        self._session_factory = session_factory
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    @property
    def backend(self) -> str:
        return self._backend

    def allow(self, key: str, *, limit: int, window_seconds: float) -> bool:
        """窗口内未超过 limit 则记一次并放行，否则拒绝。"""
        if self._backend == "database":
            return self._allow_database(key, limit=limit, window_seconds=window_seconds)
        now = self._clock()
        with self._lock:
            bucket = self._events[key]
            cutoff = now - window_seconds
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                return False
            bucket.append(now)
            return True

    def _allow_database(self, key: str, *, limit: int, window_seconds: float) -> bool:
        now = self._clock()
        cutoff = now - window_seconds
        with self._session_factory.begin() as session:
            session.execute(
                delete(RateLimitEvent)
                .where(RateLimitEvent.bucket_key == key, RateLimitEvent.ts <= cutoff)
                .execution_options(synchronize_session=False)
            )
            count = int(
                session.scalar(
                    select(func.count())
                    .select_from(RateLimitEvent)
                    .where(RateLimitEvent.bucket_key == key, RateLimitEvent.ts > cutoff)
                )
                or 0
            )
            if count >= limit:
                return False
            session.add(RateLimitEvent(bucket_key=key, ts=now))
            return True

    def reset(self) -> None:
        if self._backend == "database":
            with self._session_factory.begin() as session:
                session.execute(delete(RateLimitEvent).execution_options(synchronize_session=False))
            return
        with self._lock:
            self._events.clear()
