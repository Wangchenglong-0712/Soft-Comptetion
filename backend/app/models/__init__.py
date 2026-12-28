"""数据模型包：import 本包即完成全部模型注册。"""

from .admin_audit import AdminActionLog
from .agent import AgentRun, AgentSession
from .ai_invocation import AIInvocation
from .ai_watch import AIAutoAction, AIStrategyProposal, AIWatchLog
from .audit_chain import ReceiptAuditChain, ReceiptAuditState
from .base import Base
from .calendar_subscription import CalendarSubscription
from .channel_binding import ChannelBindCode, ChannelBinding
from .daily_brief import DailyBrief
from .decision_card import DecisionCard
from .deferred_event import DeferredEvent
from .delegation_order import DelegationOrder
from .flight_poll_log import FlightPollLog
from .flight_offer_snapshot import FlightOfferSnapshot
from .flight_reminder import FlightReminder
from .insight_report import InsightReport
from .monitor_event import MonitorEvent
from .notification_delivery import NotificationDelivery
from .notification_event import NotificationChannelEvent
from .ops import AdminSession, AdminTotpCounter, RateLimitEvent, RuntimeLock
from .order_diagnostic import OrderPollDiagnostic
from .order_scheduler_state import OrderSchedulerState
from .price_snapshot import FlightPriceSnapshot
from .receipt import Receipt
from .share import OrderMember, OrderMemberVote, OrderShare
from .source_health import SourceHealth
from .trip_plan import TripPlan
from .trip_reminder_dispatch import TripReminderDispatch
from .user import User
from .user_ai_setting import UserAISetting
from .user_identity import UserDeviceToken, UserTransferCode
from .user_preference import UserPreference
from .web_push import WebPushKey, WebPushSubscription

__all__ = [
    "Base",
    "AdminActionLog",
    "AgentRun",
    "AgentSession",
    "AIInvocation",
    "AIWatchLog",
    "AIStrategyProposal",
    "AIAutoAction",
    "ReceiptAuditChain",
    "ReceiptAuditState",
    "SourceHealth",
    "DelegationOrder",
    "MonitorEvent",
    "NotificationDelivery",
    "NotificationChannelEvent",
    "RuntimeLock",
    "RateLimitEvent",
    "AdminSession",
    "AdminTotpCounter",
    "DecisionCard",
    "DeferredEvent",
    "Receipt",
    "FlightPriceSnapshot",
    "FlightOfferSnapshot",
    "InsightReport",
    "FlightPollLog",
    "OrderPollDiagnostic",
    "OrderSchedulerState",
    "User",
    "UserAISetting",
    "UserDeviceToken",
    "UserTransferCode",
    "UserPreference",
    "TripPlan",
    "OrderShare",
    "OrderMember",
    "OrderMemberVote",
    "ChannelBinding",
    "ChannelBindCode",
    "CalendarSubscription",
    "DailyBrief",
    "FlightReminder",
    "TripReminderDispatch",
    "WebPushKey",
    "WebPushSubscription",
]
