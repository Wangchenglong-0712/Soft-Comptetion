"""后台任务跨进程租约锁：同一 SQLite 文件多进程/多实例部署时避免清扫/巡检重复执行。

设计：
- 表 runtime_locks(name PK, owner, expires_at)；owner 为进程唯一标识；
- acquire：行不存在则插入；过期或同一 owner 则续租；否则失败；
- 通过 with lock.hold(name, ttl_seconds) 使用，退出时仅释放自己持有的锁；
- 单进程内存模式下同样安全（SQLite 写事务串行化），TTL 防止进程崩溃后永久死锁。
"""

from __future__ import annotations

import logging
import os
import socket
import uuid
from contextlib import contextmanager
from datetime import timedelta

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.models import RuntimeLock
from app.services.clock import now_utc

logger = logging.getLogger(__name__)


class SchedulerLock:
    def __init__(self, session_factory: sessionmaker, *, owner: str | None = None, now_fn=None) -> None:
        self._session_factory = session_factory
        self.owner = owner or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._now_fn = now_fn or now_utc

    def acquire(self, name: str, ttl_seconds: float = 120.0) -> bool:
        now = self._now_fn()
        expires_at = now + timedelta(seconds=max(5.0, float(ttl_seconds)))
        try:
            with self._session_factory.begin() as session:
                row = session.get(RuntimeLock, name)
                if row is None:
                    session.add(
                        RuntimeLock(
                            name=name,
                            owner=self.owner,
                            expires_at=expires_at,
                            updated_at=now,
                        )
                    )
                    return True
                if row.owner == self.owner or row.expires_at <= now:
                    row.owner = self.owner
                    row.expires_at = expires_at
                    row.updated_at = now
                    return True
                return False
        except IntegrityError:
            # 并发首次插入冲突：另一个进程已抢到锁
            return False

    def renew(self, name: str, ttl_seconds: float = 120.0) -> bool:
        now = self._now_fn()
        with self._session_factory.begin() as session:
            row = session.get(RuntimeLock, name)
            if row is None or row.owner != self.owner or row.expires_at <= now:
                return False
            row.expires_at = now + timedelta(seconds=max(5.0, float(ttl_seconds)))
            row.updated_at = now
            return True

    def release(self, name: str) -> bool:
        with self._session_factory.begin() as session:
            row = session.get(RuntimeLock, name)
            if row is None or row.owner != self.owner:
                return False
            session.delete(row)
            return True

    @contextmanager
    def hold(self, name: str, ttl_seconds: float = 120.0):
        acquired = self.acquire(name, ttl_seconds=ttl_seconds)
        try:
            yield acquired
        finally:
            if acquired:
                try:
                    self.release(name)
                except Exception:  # noqa: BLE001  # 释放失败由 TTL 兜底
                    logger.exception("释放后台任务锁失败（将由 TTL 过期兜底）: %s", name)


__all__ = ["SchedulerLock"]
