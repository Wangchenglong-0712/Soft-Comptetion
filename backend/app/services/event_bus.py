"""进程内事件总线：Mock 服务发布、监视引擎/通知服务订阅。

发布同步遍历 handler 快照；单个 handler 异常不影响其他订阅者，
保证「黄牛事件被拦截」绝不影响官方事件链路的处理。
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

logger = logging.getLogger(__name__)

EventHandler = Callable[[dict[str, Any]], None]


class EventBus:
    def __init__(self) -> None:
        self._handlers: list[EventHandler] = []

    def subscribe(self, handler: EventHandler) -> Callable[[], None]:
        """订阅事件；返回退订函数（幂等）。"""

        def unsubscribe() -> None:
            try:
                self._handlers.remove(handler)
            except ValueError:
                pass

        self._handlers.append(handler)
        return unsubscribe

    def publish(self, event: dict[str, Any]) -> int:
        """发布事件，返回成功处理的 handler 数。

        遍历快照：handler 运行期间的新增订阅从下一个事件开始生效。
        """
        delivered = 0
        for handler in list(self._handlers):
            try:
                handler(event)
                delivered += 1
            except Exception:  # noqa: BLE001  # 总线必须隔离订阅者异常
                logger.exception("事件处理器异常: event_id=%s", event.get("event_id"))
        return delivered

    def clear(self) -> None:
        """清空全部订阅（测试用）。"""
        self._handlers.clear()
