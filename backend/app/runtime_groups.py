"""Runtime 分组依赖容器：按核心/消息/委托/AI/平台拆分 58 个服务依赖。

`Runtime` 通过 `__getattr__` 兼容原有 `rt.xxx` 访问方式；新增服务应按领域加入对应分组，
避免继续膨胀单一 Runtime dataclass。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class RuntimeCore:
    settings: Any
    session_factory: Any
    bus: Any
    ws_manager: Any
    scheduler_lock: Any
    rate_limiter: Any
    retention_scheduler: Any


@dataclass
class RuntimeMessaging:
    ws_notifier: Any
    notifier: Any
    notify_channels: Any
    notification_events: Any
    channel_bot: Any
    feishu_client: Any
    feishu_notifier: Any
    outbox: Any
    outbox_senders: Any
    web_push: Any
    interaction_adapters: Any


@dataclass
class RuntimeOrders:
    parser: Any
    order_service: Any
    monitor_engine: Any
    card_generator: Any
    executor: Any
    reminder_assistant: Any
    wait_insight: Any
    sweeper: Any
    real_flight_poller: Any
    mock_ticket: Any
    mock_restaurant: Any
    mock_flight: Any
    scalper: Any
    injector: Any


@dataclass
class RuntimeAI:
    ai_audit: Any
    ai_quota: Any
    local_ai: Any
    assistant: Any
    preferences: Any
    forecast: Any
    explain: Any
    agent: Any
    trip_planning: Any
    shared_delegation: Any
    share_mediator: Any
    history_memory: Any
    fare_probe: Any
    payment_proof: Any
    daily_brief: Any
    llm: Any
    vision: Any
    ai_policy: Any
    alternatives: Any
    watch_strategy: Any = None
    purchase_advisor: Any = None
    ai_watch: Any = None
    auto_actions: Any = None
    standup: Any = None


@dataclass
class RuntimePlatform:
    audit_chain: Any
    source_health: Any
    user_service: Any
    intel: Any
    local_speech: Any
    calendar_subscriptions: Any
    admin_audit: Any
    admin_sessions: Any


__all__ = [
    "RuntimeCore",
    "RuntimeMessaging",
    "RuntimeOrders",
    "RuntimeAI",
    "RuntimePlatform",
]
