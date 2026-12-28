"""运行时装配：把引擎、服务、Mock 集群组装成一个可用后端。

生产（演示）与测试共用同一装配函数，测试传内存库 + 不带 LLM，
保证"测的就是跑的"。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import sessionmaker

from app.config import Settings, get_settings
from app.engines.card_generator import CardGenerator
from app.engines.executor import Executor
from app.engines.monitor_engine import MonitorEngine
from app.engines.order_parser import OrderParser
from app.enums import OrderCategory
from app.models import DelegationOrder
from app.mock import (
    DemoInjector,
    MockFlightService,
    MockRestaurantService,
    MockScalperSource,
    MockTicketService,
)
from app.services.agent_service import AgentService
from app.services.agent_tools import AgentToolDeps
from app.services.ai_assistant import AIAssistantService
from app.services.ai_audit import AIAuditService
from app.services.ai_quota import AIQuotaGuard
from app.services.ai_policy import AIPolicyService
from app.services.admin_audit import AdminAuditService
from app.services.audit_chain import AuditChainService, configure_audit_hmac_key
from app.services.calendar_subscription import CalendarSubscriptionService
from app.services.channel_bot import ChannelBotService, FeishuClient
from app.services.daily_brief import DailyBriefService
from app.services.event_bus import EventBus
from app.services.extra_notifiers import BarkNotifier, DingTalkNotifier, WeComNotifier
from app.services.explain_service import DecisionExplainService
from app.services.history_memory import HistoryMemoryService
from app.services.fare_probe_agent import FareProbeAgent
from app.services.feishu_notifier import FeishuAppNotifier
from app.services.flight_fees import PRICE_BASIS_FINAL, PRICE_BASIS_TICKET, FlightFeeRule
from app.services.interaction_adapters import (
    AdapterRegistry,
    FeishuBotAdapter,
    GenericWebhookAdapter,
    WebhookAdapter,
)
from app.services.llm_client import DeepSeekClient, VisionClient
from app.services.local_ai import LocalAIEngine
from app.services.local_speech import LocalSpeechService
from app.services.notification_events import NotificationEventService
from app.services.notifier import MultiNotifier
from app.services.order_service import OrderService
from app.services.outbox import OutboxService
from app.services.payment_proof_ai import PaymentProofService
from app.services.preference_memory import PreferenceMemoryService
from app.services.price_forecast import PriceForecastService
from app.services.rate_limit import RateLimiter
from app.services.retention import RetentionScheduler, database_size_bytes
from app.services.scheduler_lock import SchedulerLock
from app.services.real_flight import (
    FailoverFlightSource,
    FlyAISource,
    HttpFlightSource,
    RealFlightPoller,
)
from app.services.reminder_assistant import ReminderAssistant
from app.services.shared_delegation import SharedDelegationService
from app.services.share_mediator import ShareMediatorService
from app.services.source_health import SourceHealthTracker
from app.services.sweeper import Sweeper
from app.services.trip_alternatives import TripAlternativesService
from app.services.trip_planning import TripPlanningService
from app.services.travel_intel import TravelIntelService
from app.services.user_service import UserService
from app.services.wait_insight import WaitInsightService
from app.services.weather import AmapWeatherClient
from app.services.web_push import WebPushNotifier, WebPushService
from app.services.webhook import WebhookNotifier
from app.services.ws_notifier import ConnectionManager, WSNotifier

from app.runtime_groups import (
    RuntimeAI,
    RuntimeCore,
    RuntimeMessaging,
    RuntimeOrders,
    RuntimePlatform,
)

logger = logging.getLogger(__name__)


@dataclass
class Runtime:
    """??????????????? 5 ???????? rt.<service> ?????"""

    core: RuntimeCore
    messaging: RuntimeMessaging
    orders: RuntimeOrders
    ai: RuntimeAI
    platform: RuntimePlatform

    def __getattr__(self, name: str):
        for group in (self.core, self.messaging, self.orders, self.ai, self.platform):
            try:
                return getattr(group, name)
            except AttributeError:
                continue
        raise AttributeError(f"{type(self).__name__!r} object has no attribute {name!r}")

    def group_of(self, name: str) -> str | None:
        for label, group in (
            ("core", self.core),
            ("messaging", self.messaging),
            ("orders", self.orders),
            ("ai", self.ai),
            ("platform", self.platform),
        ):
            if hasattr(group, name):
                return label
        return None



def build_runtime(
    session_factory: sessionmaker,
    *,
    settings: Settings | None = None,
    with_llm: bool = False,
) -> Runtime:
    """???????????? runtime_factory?Runtime ??????????????"""
    from app.runtime_factory import build_runtime as _assemble

    return _assemble(session_factory, settings=settings, with_llm=with_llm)
