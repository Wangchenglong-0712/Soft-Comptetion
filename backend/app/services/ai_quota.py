"""AI 云端配额原子预留：先查后调存在并发竞态，这里用短时预留把并发请求也计入上限。

- 单进程内以线程锁保护“已完成调用数 + 正在执行预留数”；
- 预留带 TTL（防止进程内异常/断连导致永久占用），请求结束由中间件释放；
- 仅用于云端调用配额；仅本地 AI 请求不占用配额。
"""

from __future__ import annotations

import threading
import time
import uuid


class AIQuotaExceeded(RuntimeError):
    """当日云端 AI 调用配额（含执行中预留）已用尽。"""

    def __init__(self, limit: int) -> None:
        self.limit = int(limit)
        super().__init__(f"今日云端 AI 调用已达上限（{self.limit} 次/日）")


class AIQuotaGuard:
    def __init__(self, audit, settings, *, reservation_ttl_seconds: float = 180.0) -> None:
        self._audit = audit
        self._settings = settings
        self._ttl = max(10.0, float(reservation_ttl_seconds))
        self._lock = threading.Lock()
        self._reservations: dict[str, dict[str, float]] = {}

    def _limit(self) -> int:
        return int(getattr(self._settings, "ai_daily_cloud_call_limit", 0) or 0)

    def _prune_locked(self, now: float) -> None:
        for user_id in list(self._reservations):
            entries = self._reservations[user_id]
            for token in [key for key, expiry in entries.items() if expiry <= now]:
                entries.pop(token, None)
            if not entries:
                self._reservations.pop(user_id, None)

    def pending_count(self, user_id: str | None) -> int:
        if not user_id:
            return 0
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            return len(self._reservations.get(user_id, {}))

    def reserve(self, user_id: str | None) -> str | None:
        """原子检查并占用一个执行中名额；超限抛 ``AIQuotaExceeded``。"""
        if not user_id:
            return None
        limit = self._limit()
        if limit <= 0:
            return None
        token = uuid.uuid4().hex
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            pending = len(self._reservations.get(user_id, {}))
            used = int(self._audit.count_cloud_today(user_id) or 0)
            if used + pending >= limit:
                raise AIQuotaExceeded(limit)
            self._reservations.setdefault(user_id, {})[token] = now + self._ttl
        return token

    def release(self, token: str | None) -> None:
        if not token:
            return
        with self._lock:
            for entries in self._reservations.values():
                if token in entries:
                    entries.pop(token, None)
                    return

    def has_capacity(self, user_id: str | None) -> bool:
        """供后台/机器人服务只读判断（计入执行中预留）；不占用名额。"""
        if not user_id:
            return True
        limit = self._limit()
        if limit <= 0:
            return True
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            pending = len(self._reservations.get(user_id, {}))
        used = int(self._audit.count_cloud_today(user_id) or 0)
        return used + pending < limit


__all__ = ["AIQuotaExceeded", "AIQuotaGuard"]
