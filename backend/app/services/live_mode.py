"""真实模式（live-only）标识：用户端结构化委托只接受真实数据源事件与官方链接下单。

- 用户端新建委托在 conditions 写入 ``live_only="true"``（内部标记，不出现在偏好展示里）；
- MonitorEngine 对 live-only 委托忽略 Mock 注入事件（source_type != "real"）；
- Executor 对 live-only 委托绝不降级到 Mock 下单：真实事件缺少官方预订链接时回蹲守并记失败回执。
"""

from __future__ import annotations

LIVE_ONLY_KEY = "live_only"


def is_live_only(order) -> bool:
    cond = getattr(order, "conditions", None) or {}
    return str(cond.get(LIVE_ONLY_KEY, "")).strip().lower() in ("true", "1", "yes")


def is_real_flight_event(event: dict) -> bool:
    payload = (event or {}).get("payload") or {}
    return (event or {}).get("source") == "flight" and str(payload.get("source_type") or "") == "real"
