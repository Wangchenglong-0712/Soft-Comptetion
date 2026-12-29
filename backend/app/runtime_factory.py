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
from app.services.ai_auto_actions import AIAutoActionService
from app.services.ai_quota import AIQuotaGuard
from app.services.ai_policy import AIPolicyService
from app.services.ai_watch import AIWatchService
from app.services.purchase_advisor import PurchaseAdvisorService
from app.services.watch_strategy import WatchStrategyService
from app.services.admin_audit import AdminAuditService
from app.services.admin_sessions import AdminSessionService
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
from app.services.standup import StandupService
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


from app.runtime import Runtime
from app.runtime_groups import (
    RuntimeAI,
    RuntimeCore,
    RuntimeMessaging,
    RuntimeOrders,
    RuntimePlatform,
)

def build_runtime(
    session_factory: sessionmaker,
    *,
    settings: Settings | None = None,
    with_llm: bool = False,
) -> Runtime:
    settings = settings or get_settings()

    bus = EventBus()
    ws_manager = ConnectionManager()
    ws_notifier = WSNotifier(ws_manager, session_factory=session_factory)
    outbox = OutboxService(
        session_factory,
        base_backoff_seconds=settings.notification_outbox_base_backoff_seconds,
        default_max_attempts=settings.notification_outbox_max_attempts,
    )
    feishu_client = FeishuClient(settings)
    feishu_notifier = FeishuAppNotifier(
        session_factory,
        feishu_client,
        outbox=outbox,
        max_attempts=settings.notification_outbox_max_attempts,
        retry_base_seconds=settings.notification_outbox_base_backoff_seconds,
    )

    # 没配 DeepSeek key 时直接走规则解析，不发起注定失败的外网调用（也避免等待超时）
    if with_llm:
        llm = DeepSeekClient(settings) if settings.deepseek_api_key else None
        vision_key_ready = bool(
            settings.ai_vision_api_key
            or ("deepseek" in settings.ai_vision_base_url.lower() and settings.deepseek_api_key)
        )
        vision = VisionClient(settings) if vision_key_ready else None
    else:
        llm = None
        vision = None
    parser = OrderParser(llm)
    order_service = OrderService(session_factory)
    configure_audit_hmac_key(
        settings.audit_chain_hmac_key, settings.audit_chain_hmac_key_previous
    )
    audit_chain = AuditChainService(
        session_factory,
        hmac_key=settings.audit_chain_hmac_key,
        hmac_key_previous=settings.audit_chain_hmac_key_previous,
    )
    user_service = UserService(session_factory)
    rate_limiter = RateLimiter(
        session_factory=session_factory, backend=settings.rate_limit_backend
    )
    scheduler_lock = SchedulerLock(session_factory)

    # 监视引擎订阅事件总线，触发决策卡时实时广播
    # 天气客户端只在配置了高德 key 时启用（无 key 优雅降级）
    weather_client = AmapWeatherClient(settings) if settings.gaode_api_key else None
    # 免 Key / 复用已有 Key 的公开情报源（Open-Meteo / NOAA / OpenSky / 高德扩展 / 汇率 / 节假日等）
    intel = TravelIntelService(settings)
    card_generator = CardGenerator(
        weather_client=weather_client,
        intel=intel,
        confirm_window_minutes=settings.card_confirm_window_minutes,
    )  # price_board 由 runtime 在 mock 服务创建后通过 bind_price_board 注入
    quiet_hours = None
    if settings.quiet_hours_start is not None and settings.quiet_hours_end is not None:
        quiet_hours = (int(settings.quiet_hours_start), int(settings.quiet_hours_end))
    # Web Push（VAPID）：普通用户无飞书时也能在手机页面关闭后收到系统通知
    web_push = WebPushService(session_factory, settings)
    # 通知扇出：站内 WebSocket 必选；可选外部通道（Web Push / Webhook 群机器人 / 国内补通道 / 飞书应用私聊）
    notification_events = NotificationEventService(session_factory)
    notifier_channels: list[Any] = [ws_notifier]
    notify_channels: dict[str, Any] = {"ws": ws_notifier}
    if web_push.enabled:
        web_push_notifier = WebPushNotifier(web_push, session_factory)
        notifier_channels.append(web_push_notifier)
        notify_channels["web_push"] = web_push_notifier
    if settings.notify_webhook_url:
        webhook_notifier = WebhookNotifier(
            settings.notify_webhook_url,
            outbox=outbox,
            max_attempts=settings.notification_outbox_max_attempts,
            retry_base_seconds=settings.notification_outbox_base_backoff_seconds,
        )
        notifier_channels.append(webhook_notifier)
        notify_channels["webhook"] = webhook_notifier
    extra_notifiers: dict[str, Any] = {}
    for channel_name, channel_url, notifier_cls in (
        ("wecom", settings.notify_wecom_webhook_url, WeComNotifier),
        ("dingtalk", settings.notify_dingtalk_webhook_url, DingTalkNotifier),
        ("bark", settings.notify_bark_url, BarkNotifier),
    ):
        if not channel_url:
            continue
        extra_notifier = notifier_cls(
            channel_url,
            outbox=outbox,
            max_attempts=settings.notification_outbox_max_attempts,
            retry_base_seconds=settings.notification_outbox_base_backoff_seconds,
        )
        extra_notifiers[channel_name] = extra_notifier
        notifier_channels.append(extra_notifier)
        notify_channels[channel_name] = extra_notifier
    if feishu_client.configured:
        notifier_channels.append(feishu_notifier)
        notify_channels["feishu_app"] = feishu_notifier
    notifier: Any = (
        MultiNotifier(notifier_channels, recorder=notification_events.record)
        if len(notifier_channels) > 1
        else ws_notifier
    )
    monitor_engine = MonitorEngine(
        session_factory,
        bus,
        notifier=notifier,
        card_generator=card_generator,
        quiet_hours=quiet_hours,
    )

    # 数据源健康度与熔断（全进程共享；真实巡检与 Mock 注入互不影响）
    source_alert_webhook = (
        WebhookNotifier(settings.source_health_alert_webhook_url, outbox=outbox)
        if settings.source_health_alert_webhook_url
        else None
    )

    def _on_source_alert(alert: dict) -> None:
        ws_notifier.push_source_alert(alert)
        if source_alert_webhook is not None:
            source_alert_webhook.send_source_alert(alert)

    source_health = SourceHealthTracker(
        session_factory,
        source="flyai",
        failure_threshold=settings.source_health_failure_threshold,
        failure_rate_threshold=settings.source_health_failure_rate_threshold,
        window_size=settings.source_health_window_size,
        window_min_samples=settings.source_health_window_min_samples,
        base_cooldown_seconds=settings.real_flight_interval_seconds,
        max_backoff_factor=settings.source_health_max_backoff_factor,
        on_alert=_on_source_alert,
    )

    mock_ticket = MockTicketService(session_factory, bus)
    mock_restaurant = MockRestaurantService(session_factory, bus)
    mock_flight = MockFlightService(session_factory, bus)
    scalper = MockScalperSource(session_factory, bus)
    # 机票场景：决策卡携带同航线竞品现价对比
    card_generator.bind_price_board(mock_flight)
    injector = DemoInjector(mock_ticket, mock_restaurant, mock_flight, scalper)

    executor = Executor(
        session_factory,
        {
            OrderCategory.TICKET: mock_ticket,
            OrderCategory.RESTAURANT: mock_restaurant,
            OrderCategory.FLIGHT: mock_flight,
        },
        payment_timeout_minutes=settings.payment_timeout_minutes,
    )

    # 出行提醒助手：为已成交机票单生成乘机必备清单，并在订票成功/出发前一天/当天推送提醒
    reminder_assistant = ReminderAssistant(
        session_factory,
        notifier,
        weather_client=weather_client,
        intel=intel,
        quiet_hours=quiet_hours,
        day_reminder_lead_hours=settings.day_reminder_lead_hours,
    )

    # 真实机票含税估算（票面价 + 机场建设费 + 燃油附加费）：快照/洞察与巡检共用同一口径
    fee_rule = FlightFeeRule(
        include_fees=settings.flight_fare_include_fees,
        airport_fee=settings.flight_airport_fee,
        fuel_short=settings.flight_fuel_surcharge_short,
        fuel_long=settings.flight_fuel_surcharge_long,
        distance_threshold_km=settings.flight_fuel_distance_threshold_km,
        child_ticket_factor=settings.flight_child_ticket_factor,
        infant_ticket_factor=settings.flight_infant_ticket_factor,
        child_fuel_factor=settings.flight_child_fuel_factor,
        infant_fuel_factor=settings.flight_infant_fuel_factor,
        child_airport_fee=settings.flight_child_airport_fee,
        infant_airport_fee=settings.flight_infant_airport_fee,
        international_airport_fee=settings.flight_international_airport_fee,
        international_fuel_short=settings.flight_international_fuel_short,
        international_fuel_long=settings.flight_international_fuel_long,
        international_fuel_threshold_km=settings.flight_international_fuel_threshold_km,
        international_tax_estimate=settings.flight_international_tax_estimate,
        international_child_ticket_factor=settings.flight_international_child_ticket_factor,
        international_infant_ticket_factor=settings.flight_international_infant_ticket_factor,
    )
    price_basis = PRICE_BASIS_FINAL if settings.flight_fare_include_fees else PRICE_BASIS_TICKET

    # 等待洞察 / What-if：24h 无命中或起飞前仍未蹲到时主动推体检卡（只读估算，不自动改单）
    wait_insight = WaitInsightService(
        session_factory,
        ws_notifier,
        enabled=settings.wait_insight_enabled,
        history_days=settings.wait_insight_history_days,
        no_hit_hours=settings.wait_insight_no_hit_hours,
        pre_departure_days=settings.wait_insight_pre_departure_days,
        price_basis=price_basis,
    )

    # 清扫器：卡片超时释放 / 有效期自动放弃 / 临近截止提醒；
    # 每轮后补发免打扰暂存事件 + 扫描并推送出行提醒 + 等待洞察自动触发 + 重试失败通知
    outbox_webhook_sender = WebhookNotifier(
        settings.notify_webhook_url or "https://outbox.invalid", outbox=None
    )
    outbox_senders = {"webhook": outbox_webhook_sender.send_raw}
    for channel_name, extra_notifier in extra_notifiers.items():
        outbox_senders[channel_name] = extra_notifier.send_raw
    if feishu_client.configured:
        outbox_senders["feishu_app"] = feishu_notifier.send_payload

    retention_scheduler = RetentionScheduler(
        session_factory,
        enabled=settings.retention_auto_enabled,
        days=settings.retention_days,
        interval_seconds=settings.retention_interval_seconds,
    )
    capacity_warned = {"value": False}

    def _check_db_capacity() -> None:
        size = database_size_bytes(settings.database_url)
        limit_bytes = int(settings.retention_db_warn_mb) * 1024 * 1024
        if size > limit_bytes and not capacity_warned["value"]:
            capacity_warned["value"] = True
            logger.warning(
                "database capacity warning: %.1f MB exceeds RETENTION_DB_WARN_MB=%s MB "
                "(consider backup + prune)",
                size / (1024 * 1024),
                settings.retention_db_warn_mb,
            )

    def _after_sweep() -> None:
        monitor_engine.flush_deferred()
        reminder_assistant.tick()
        try:
            wait_insight.tick()
        except Exception:  # noqa: BLE001  # 等待洞察失败不影响清扫结果
            logger.exception("等待洞察自动触发异常（忽略）")
        try:
            daily_brief.tick()
        except Exception:  # noqa: BLE001  # 每日简报失败不影响清扫结果
            logger.exception("AI 守候日报自动触发异常（忽略）")
        try:
            ai_watch.tick()
        except Exception:  # noqa: BLE001  # AI 值守回合失败不影响清扫结果
            logger.exception("AI 值守回合自动触发异常（忽略）")
        try:
            outbox.retry_due(outbox_senders)
        except Exception:  # noqa: BLE001  # 通知重试失败不影响清扫结果
            logger.exception("通知 outbox 重试异常（忽略）")
        try:
            retention_scheduler.maybe_run()
        except Exception:  # noqa: BLE001  # 自动清理失败不影响清扫结果
            logger.exception("自动保留期清理异常（忽略）")
        _check_db_capacity()

    sweeper = Sweeper(
        session_factory,
        ws_notifier,
        after_sweep=_after_sweep,
        scheduler_lock=scheduler_lock,
        lock_ttl_seconds=max(60.0, min(600.0, float(settings.real_flight_interval_seconds) * 2)),
        payment_timeout_minutes=settings.payment_timeout_minutes,
        payment_warn_minutes=settings.payment_warn_minutes,
    )

    # 真实盯票（飞猪 FlyAI + 可选第二真实数据源故障切换）：开关启用时装配，事件走同一条总线
    real_flight_poller = None
    flight_source: Any = None
    if settings.real_flight_enabled:
        def _on_flyai_parse_failure(count: int, reason: str) -> None:
            health_snapshot = source_health.status()
            _on_source_alert(
                {
                    "type": "source_health",
                    "event": "parse_failed",
                    "source": "flyai",
                    "message": (
                        f"FlyAI 输出连续 {count} 次解析失败（{reason}），"
                        "疑似上游改版/限流，请检查探活脚本与解析适配"
                    ),
                    "health": health_snapshot,
                }
            )

        flight_sources: list = [
            FlyAISource(
                settings.flyai_cli_path,
                timeout_seconds=settings.flyai_timeout_seconds,
                retries=settings.flyai_retries,
                fee_rule=fee_rule,
                parse_failure_alert_threshold=settings.flyai_parse_failure_alert_threshold,
                on_parse_failure=_on_flyai_parse_failure,
            )
        ]
        if settings.flight_secondary_source_enabled and settings.flight_secondary_source_url:
            flight_sources.append(
                HttpFlightSource(
                    settings.flight_secondary_source_name,
                    settings.flight_secondary_source_url,
                    token=settings.flight_secondary_source_token,
                    timeout_seconds=settings.flight_secondary_source_timeout_seconds,
                    fee_rule=fee_rule,
                )
            )
        flight_source = (
            FailoverFlightSource(flight_sources) if len(flight_sources) > 1 else flight_sources[0]
        )
        real_flight_poller = RealFlightPoller(
            session_factory,
            bus,
            flight_source,
            health_tracker=source_health,
            health_enabled=settings.source_health_enabled,
            price_basis=price_basis,
            scheduler_lock=scheduler_lock,
            lock_ttl_seconds=max(60.0, min(600.0, float(settings.real_flight_interval_seconds) * 2)),
            re_alert_cooldown_minutes=settings.re_alert_cooldown_minutes,
            notifier=notifier,
            health_per_route=settings.source_health_per_route_enabled,
            fee_rule=fee_rule,
            adaptive_polling=settings.real_flight_adaptive_polling_enabled,
            base_interval_seconds=settings.real_flight_interval_seconds,
            near_departure_days=settings.real_flight_near_departure_days,
            near_departure_interval_seconds=settings.real_flight_near_departure_interval_seconds,
            high_priority_interval_seconds=settings.real_flight_high_priority_interval_seconds,
            refresh_wait_seconds=settings.refresh_wait_seconds,
            refresh_debounce_seconds=settings.refresh_debounce_seconds,
        )

        def _on_refresh_complete(order_id: int, result: dict) -> None:
            try:
                with session_factory() as session:
                    order = session.get(DelegationOrder, order_id)
                    if order is not None:
                        ws_notifier.push_refresh_result(order.id, order.user_id, result)
            except Exception:  # noqa: BLE001  # 推送结果失败不影响巡检
                logger.exception("推送定向刷新结果失败（忽略）: order=%s", order_id)

        real_flight_poller.set_refresh_listener(_on_refresh_complete)
        # 免打扰时段暂存事件在早上补发前先复核实时行情（售罄/涨价/已起飞则不推旧卡）
        monitor_engine.set_event_revalidator(real_flight_poller.revalidate_event)

    # 看板时间线：所有原始事件（含黄牛）都广播给前端
    bus.subscribe(ws_notifier.push_event)

    # ---------- AI+ 能力装配（P1/P2）：云端不可用时自动降级本地模型/规则 ----------
    local_ai = LocalAIEngine(enabled=settings.local_ai_enabled)
    ai_audit = AIAuditService(session_factory, enabled=settings.ai_audit_enabled, settings=settings)
    ai_quota = AIQuotaGuard(ai_audit, settings)
    ai_policy = AIPolicyService(session_factory)
    # AI 模拟下单核价智能体：只读打开官方下单页观察费用；登录/验证码不绕过，必要时 AI/规则估算
    fare_probe = FareProbeAgent(
        settings,
        session_factory=session_factory,
        source=flight_source if settings.real_flight_enabled else None,
        llm=llm,
        audit=ai_audit,
        fee_rule=fee_rule,
        ai_policy=ai_policy,
        ai_quota=ai_quota,
    )
    payment_proof = PaymentProofService(
        session_factory,
        settings,
        vision=vision,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    if (
        real_flight_poller is not None
        and settings.fare_probe_enabled
        and settings.fare_probe_on_hit_enabled
    ):
        real_flight_poller.set_fare_probe(fare_probe)
    preferences = PreferenceMemoryService(session_factory, enabled=settings.ai_preference_enabled)
    assistant = AIAssistantService(
        settings,
        parser=parser,
        llm=llm,
        vision=vision,
        local_engine=local_ai,
        preferences=preferences,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    forecast = PriceForecastService(
        session_factory,
        enabled=settings.ai_forecast_enabled,
        history_days=settings.ai_forecast_history_days,
        price_basis=price_basis,
        local_engine=local_ai,
    )
    daily_brief = DailyBriefService(
        session_factory,
        settings,
        notifier=notifier,
        forecast=forecast,
        llm=llm,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    explain = DecisionExplainService(
        session_factory,
        settings,
        forecast=forecast,
        wait_insight=wait_insight,
        preferences=preferences,
        llm=llm,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    history_memory = HistoryMemoryService(session_factory)
    trip_planning = TripPlanningService(
        session_factory,
        settings,
        weather_client=weather_client,
        intel=intel,
        llm=llm,
        vision=vision,
        local_engine=local_ai,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    shared_delegation = SharedDelegationService(
        session_factory,
        order_service=order_service,
        local_engine=local_ai,
        enabled=settings.ai_shared_delegation_enabled,
        code_ttl_hours=settings.share_code_ttl_hours,
    )
    share_mediator = ShareMediatorService(
        settings,
        shared_delegation=shared_delegation,
        forecast=forecast,
        llm=llm,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    alternatives = TripAlternativesService(
        session_factory,
        price_basis=price_basis,
        history_days=settings.ai_forecast_history_days,
    )
    # AI 主理值守：策略师（目标→放宽阶梯/建议）+ 购买顾问（命中时刻建议）+ 事件驱动值守回合
    watch_strategy = WatchStrategyService(
        session_factory,
        settings,
        wait_insight=wait_insight,
        alternatives=alternatives,
        forecast=forecast,
        llm=llm,
        audit=ai_audit,
        ai_policy=ai_policy,
        order_service=order_service,
        ws_notifier=ws_notifier,
    )
    purchase_advisor = PurchaseAdvisorService(
        session_factory,
        settings,
        explain=explain,
        alternatives=alternatives,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    auto_actions = AIAutoActionService(
        session_factory,
        settings,
        reminder_assistant=reminder_assistant,
        alternatives=alternatives,
        strategy=watch_strategy,
        advisor=purchase_advisor,
        ws_notifier=ws_notifier,
        audit=ai_audit,
    )
    ai_watch = AIWatchService(
        session_factory,
        settings,
        notifier=notifier,
        ws_notifier=ws_notifier,
        forecast=forecast,
        wait_insight=wait_insight,
        strategy=watch_strategy,
        advisor=purchase_advisor,
        auto_actions=auto_actions,
        llm=llm,
        audit=ai_audit,
        ai_policy=ai_policy,
    )
    if real_flight_poller is not None:
        try:
            real_flight_poller.set_poll_listener(ai_watch.on_poll)
        except Exception:  # noqa: BLE001
            logger.exception("挂载巡检后的 AI 值守监听失败（忽略）")
    try:
        monitor_engine.add_card_listener(
            lambda order, card: ai_watch.on_card_hit(order.id, card.id)
        )
    except Exception:  # noqa: BLE001
        logger.exception("挂载决策卡命中后的 AI 值守监听失败（忽略）")
    agent_deps = AgentToolDeps(
        session_factory=session_factory,
        settings=settings,
        order_service=order_service,
        assistant=assistant,
        parser=parser,
        forecast=forecast,
        wait_insight=wait_insight,
        trip_planning=trip_planning,
        reminder_assistant=reminder_assistant,
        preferences=preferences,
        shared_delegation=shared_delegation,
        share_mediator=share_mediator,
        history_memory=history_memory,
        audit=ai_audit,
        fare_probe=fare_probe,
        watch_strategy=watch_strategy,
        purchase_advisor=purchase_advisor,
        ai_watch=ai_watch,
    )
    agent_service = AgentService(
        agent_deps,
        llm=llm,
        local_engine=local_ai,
        ws_notifier=ws_notifier,
        ai_policy=ai_policy,
    )
    standup = StandupService(
        session_factory,
        settings,
        daily_brief=daily_brief,
        agent=agent_service,
        watch_strategy=watch_strategy,
        preferences=preferences,
        ai_watch=ai_watch,
        auto_actions=auto_actions,
    )
    channel_bot = ChannelBotService(
        session_factory,
        settings,
        order_service=order_service,
        assistant=assistant,
        audit=ai_audit,
        feishu=feishu_client,
        agent=agent_service,
        executor=executor,
        ws_notifier=ws_notifier,
        flight_poller=real_flight_poller,
        ai_quota=ai_quota,
    )

    interaction_adapters = AdapterRegistry(
        [
            WebhookAdapter(settings),
            FeishuBotAdapter(settings),
            GenericWebhookAdapter(settings),
        ]
    )
    local_speech = LocalSpeechService(settings)
    calendar_subscriptions = CalendarSubscriptionService(session_factory)
    admin_audit = AdminAuditService(session_factory)
    admin_sessions = AdminSessionService(session_factory)

    return Runtime(
        core=RuntimeCore(
            settings=settings,
            session_factory=session_factory,
            bus=bus,
            ws_manager=ws_manager,
            scheduler_lock=scheduler_lock,
            rate_limiter=rate_limiter,
            retention_scheduler=retention_scheduler,
        ),
        messaging=RuntimeMessaging(
            ws_notifier=ws_notifier,
            notifier=notifier,
            notify_channels=notify_channels,
            notification_events=notification_events,
            channel_bot=channel_bot,
            feishu_client=feishu_client,
            feishu_notifier=feishu_notifier if feishu_client.configured else None,
            outbox=outbox,
            outbox_senders=outbox_senders,
            web_push=web_push,
            interaction_adapters=interaction_adapters,
        ),
        orders=RuntimeOrders(
            parser=parser,
            order_service=order_service,
            monitor_engine=monitor_engine,
            card_generator=card_generator,
            executor=executor,
            reminder_assistant=reminder_assistant,
            wait_insight=wait_insight,
            sweeper=sweeper,
            real_flight_poller=real_flight_poller,
            mock_ticket=mock_ticket,
            mock_restaurant=mock_restaurant,
            mock_flight=mock_flight,
            scalper=scalper,
            injector=injector,
        ),
        ai=RuntimeAI(
            ai_audit=ai_audit,
            ai_quota=ai_quota,
            local_ai=local_ai,
            assistant=assistant,
            preferences=preferences,
            forecast=forecast,
            explain=explain,
            agent=agent_service,
            trip_planning=trip_planning,
            shared_delegation=shared_delegation,
            share_mediator=share_mediator,
            history_memory=history_memory,
            fare_probe=fare_probe,
            payment_proof=payment_proof,
            daily_brief=daily_brief,
            llm=llm,
            vision=vision,
            ai_policy=ai_policy,
            alternatives=alternatives,
            watch_strategy=watch_strategy,
            purchase_advisor=purchase_advisor,
            ai_watch=ai_watch,
            auto_actions=auto_actions,
            standup=standup,
        ),
        platform=RuntimePlatform(
            audit_chain=audit_chain,
            source_health=source_health,
            user_service=user_service,
            intel=intel,
            local_speech=local_speech,
            calendar_subscriptions=calendar_subscriptions,
            admin_audit=admin_audit,
            admin_sessions=admin_sessions,
        ),
    )
