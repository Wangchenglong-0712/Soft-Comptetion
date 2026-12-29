"""应用配置：从环境变量 / .env 加载；密钥绝不硬编码、绝不入库。

工程化约束：数值/范围在进程启动时由 pydantic 校验（快速失败）；非法阈值直接拒绝启动，
避免运行期出现负周期、除零或只配置了一半的免打扰时段。
"""

from __future__ import annotations

import base64
import binascii
import shutil
from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.services.client_ip import validate_trusted_proxies

# 固定读取 backend/.env（与启动目录无关），避免从仓库根目录启动时漏载 DeepSeek / 高德 Key
_ENV_FILE = Path(__file__).resolve().parents[1] / ".env"


def default_flyai_cli_path() -> str:
    """优先从 PATH 解析 FlyAI CLI，找不到再回退到 conda dasai 默认安装位置。"""
    for name in ("flyai", "flyai.cmd", "flyai.CMD", "flyai.exe"):
        found = shutil.which(name)
        if found:
            return found
    return "C:/miniconda3/envs/dasai/flyai.cmd"


def normalize_totp_secret(secret: str | None) -> str:
    """规范化 Base32 TOTP 密钥（去空格/短横线并转大写）；非法返回空串。"""
    raw = str(secret or "").strip().replace(" ", "").replace("-", "").upper()
    if not raw:
        return ""
    padding = "=" * (-len(raw) % 8)
    try:
        base64.b32decode(raw + padding, casefold=True)
    except (binascii.Error, ValueError):
        return ""
    return raw


class Settings(BaseSettings):
    """全局配置项（带边界校验）。"""

    app_name: str = Field(default="wingwatch", min_length=1, max_length=64)
    env: str = Field(default="dev", min_length=1, max_length=32)
    # 后台清扫器（卡片超时/有效期/提醒/等待洞察）；测试可关闭以保证内存库单连接下的确定性
    background_sweeper_enabled: bool = True
    # 相对 backend/ 运行目录；*.db 已在 .gitignore 中
    # 说明：数据文件名沿用品牌更名前的 wait4you.db，保证已有业务数据无损兼容（仅存储文件名，不对外展示）
    database_url: str = Field(default="sqlite:///data/wait4you.db", min_length=1)

    # 日志：级别与输出格式（JsonFormatter 便于日志采集；默认人类可读）
    log_level: str = "INFO"
    log_json: bool = False

    # 数据生命周期：自动保留期清理 + SQLite 容量告警 + 演示重置前自动备份
    retention_auto_enabled: bool = True
    retention_days: int = Field(default=90, ge=1, le=3650)
    retention_interval_seconds: float = Field(default=86400.0, ge=60.0, le=2592000.0)
    retention_db_warn_mb: int = Field(default=512, ge=1, le=1_000_000)
    demo_backup_enabled: bool = True
    demo_backup_keep: int = Field(default=5, ge=1, le=100)

    # DeepSeek（委托单解析用，W2 接入；key 只从环境变量或 .env 读取）
    deepseek_api_key: str | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_timeout_seconds: float = Field(default=8.0, ge=0.1, le=120.0)
    deepseek_max_retries: int = Field(default=1, ge=0, le=4)
    deepseek_backoff_seconds: float = Field(default=0.3, ge=0.0, le=10.0)

    # 高德开放平台（W5 真实公共 API 点缀预留）
    gaode_api_key: str | None = None

    # ---------- AI+ 能力（P1/P2：全部可选增强，失败自动降级到本地模型/规则） ----------
    # AI 副驾：一句话/截图 → 结构化草稿（只回填表单，不直接下单）
    ai_assistant_enabled: bool = True
    ai_audit_enabled: bool = True
    # 价格预测/最佳蹲守时机（本地统计学习，零网络）
    ai_forecast_enabled: bool = True
    ai_forecast_history_days: int = Field(default=30, ge=7, le=180)
    # 长期偏好记忆（从本人委托/改单行为学习，显式可编辑/清空）
    ai_preference_enabled: bool = True
    # 多模态行程规划（默认接 DeepSeek deepseek-flash，复用 DEEPSEEK_API_KEY；
    # 也可单独配置 OpenAI 兼容视觉模型）
    ai_trip_plan_enabled: bool = True
    ai_vision_base_url: str = "https://api.deepseek.com"
    ai_vision_api_key: str | None = None
    ai_vision_model: str = "deepseek-flash"
    ai_vision_timeout_seconds: float = Field(default=20.0, ge=0.1, le=120.0)
    ai_max_image_bytes: int = Field(default=2_000_000, ge=1024, le=10_000_000)
    # 共享委托/搭子偏好协调
    ai_shared_delegation_enabled: bool = True
    ai_share_mediator_enabled: bool = True
    share_code_ttl_hours: int = Field(default=72, ge=1, le=720)
    # 飞书应用机器人入站回调（可选；配置 token 后校验，未配置时按开发模式放行）
    feishu_verification_token: str | None = None
    feishu_app_id: str | None = None
    feishu_app_secret: str | None = None
    # 飞书事件签名校验密钥（配置后强制校验 X-Lark-Signature 与时间戳，防伪造/重放）
    feishu_encrypt_key: str | None = None
    # 通用签名入站参考适配器（P-04；默认关闭，配置密钥并显式启用后接受 HMAC 签名 JSON）
    generic_adapter_enabled: bool = False
    generic_adapter_secret: str | None = None
    feishu_event_max_age_seconds: int = Field(default=300, ge=30, le=3600)
    feishu_api_base_url: str = "https://open.feishu.cn"
    feishu_timeout_seconds: float = Field(default=8.0, ge=0.1, le=60.0)
    # 外部通知失败持久化重试（outbox）
    notification_outbox_max_attempts: int = Field(default=5, ge=1, le=20)
    notification_outbox_base_backoff_seconds: float = Field(default=30.0, ge=1.0, le=3600.0)
    # 本地轻量意图模型（端侧降级推理，随仓库提供权重文件）
    local_ai_enabled: bool = True
    # AI 智能体编排（工具调用 + 规划/观察循环 + 多轮记忆 + 待确认方案）
    ai_agent_enabled: bool = True
    ai_agent_max_steps: int = Field(default=6, ge=1, le=12)
    ai_agent_max_tool_calls: int = Field(default=8, ge=1, le=20)
    ai_agent_history_turns: int = Field(default=6, ge=0, le=30)
    ai_agent_max_text_chars: int = Field(default=1000, ge=50, le=4000)
    ai_agent_max_pending_proposals: int = Field(default=8, ge=1, le=30)
    # 决策解释（买/等/确认的可解释建议：预测校准 + 等待体检 + 偏好事实 + 云端叙述护栏）
    ai_explain_enabled: bool = True
    # AI 主动守候日报（Ambient AI）：每日到点后为有活跃委托的用户生成一份有事实依据的简报
    ai_daily_brief_enabled: bool = True
    ai_daily_brief_hour: int = Field(default=8, ge=0, le=23)
    # AI 主理值守回合（事件驱动）：巡检/命中/定时评估软性提醒、静默观察与策略建议
    ai_watch_enabled: bool = True
    ai_watch_min_interval_minutes: int = Field(default=360, ge=1, le=10080)
    ai_watch_notify_cooldown_minutes: int = Field(default=360, ge=0, le=10080)
    ai_watch_price_drop_notify_pct: float = Field(default=5.0, ge=0.1, le=100.0)
    ai_watch_max_orders_per_tick: int = Field(default=50, ge=1, le=500)
    # AI 可逆小代办：仅当委托 ai_autonomy=assist 时触发（可一键撤销，非交易）
    ai_auto_actions_enabled: bool = True

    # 决策卡确认窗口（分钟）：超时自动释放回蹲守，不确认绝不乱买
    card_confirm_window_minutes: int = Field(default=15, ge=1, le=1440)
    # 真实链接单待付款时限（分钟）：超时自动释放回蹲守（避免永久占用一人一单名额）
    payment_timeout_minutes: int = Field(default=60, ge=5, le=43200)
    # 决策卡超时未确认后，同一报价再次触达的最短冷却（分钟）；0 表示立即允许
    re_alert_cooldown_minutes: int = Field(default=180, ge=0, le=1440)
    # 待付款超时提醒：距离截止不足 N 分钟时催办一次（幂等）
    payment_warn_minutes: int = Field(default=15, ge=1, le=1440)
    # 出发当天提醒提前量（小时）：按实际起飞时间提前 N 小时提醒，而非固定 06:00
    day_reminder_lead_hours: int = Field(default=3, ge=1, le=24)
    # 真实数据源按航线熔断：同一航线连续失败/空结果只隔离该航线，不影响其他航线
    source_health_per_route_enabled: bool = True
    # 真实盯票（飞猪 FlyAI CLI，dasai 环境内全局 npm 包）
    real_flight_enabled: bool = False
    real_flight_interval_seconds: float = Field(default=1800.0, gt=0, le=86400.0)
    # 自适应轮询：临近出发（≤N 天）或高优先级委托按更短周期巡检，其余仍按基础周期
    real_flight_adaptive_polling_enabled: bool = True
    real_flight_near_departure_days: int = Field(default=3, ge=1, le=14)
    real_flight_near_departure_interval_seconds: float = Field(default=300.0, gt=0, le=86400.0)
    real_flight_high_priority_interval_seconds: float = Field(default=600.0, gt=0, le=86400.0)
    flyai_cli_path: str = Field(default_factory=default_flyai_cli_path)
    # 可选第二真实数据源（通用 HTTP JSON 适配器；主源失败时自动故障切换）
    flight_secondary_source_enabled: bool = False
    flight_secondary_source_name: str = Field(default="secondary", min_length=1, max_length=32)
    flight_secondary_source_url: str | None = None
    flight_secondary_source_token: str | None = None
    flight_secondary_source_timeout_seconds: float = Field(default=8.0, ge=0.1, le=60.0)
    refresh_wait_seconds: float = Field(default=12.0, ge=0.5, le=120.0)
    refresh_debounce_seconds: float = Field(default=5.0, ge=0.0, le=300.0)
    flyai_timeout_seconds: float = Field(default=45.0, ge=1.0, le=300.0)
    flyai_retries: int = Field(default=1, ge=0, le=5)
    # 解析失败（非 JSON / 结构异常）连续达到阈值触发管理员告警，便于发现上游改版
    flyai_parse_failure_alert_threshold: int = Field(default=3, ge=1, le=100)
    # 限流存储后端：memory（单进程默认）或 database（SQLite 共享，支持多进程/多实例）
    rate_limit_backend: str = Field(default="memory", pattern="^(memory|database)$")
    # 单进程约束：WS/事件总线/后台任务为进程内状态；默认拒绝多 worker 启动
    allow_multi_worker: bool = False
    # 强制 HTTPS：开启后非 HTTPS 请求被拒绝（可信代理后的 X-Forwarded-Proto=https 视为 HTTPS）
    require_https: bool = False
    # 反向代理信任列表（逗号分隔 IP/CIDR）：仅当 TCP 对端属于可信代理时才解析 X-Forwarded-For
    trusted_proxies: str = ""

    # 真实机票含税估算（FlyAI 只返回票面价 ticketPrice；默认按国内航线成人标准累加）
    # 机场建设费（民航发展基金）默认 50 元/人/航段；燃油附加费默认 800 公里(含)以下 80 元、
    # 800 公里以上 150 元/航段（2026-12-05 起标准，按月联动调整，变化时改 .env 即可）
    flight_fare_include_fees: bool = True
    flight_airport_fee: int = Field(default=50, ge=0, le=1000)
    flight_fuel_surcharge_short: int = Field(default=80, ge=0, le=5000)
    flight_fuel_surcharge_long: int = Field(default=150, ge=0, le=5000)
    flight_fuel_distance_threshold_km: int = Field(default=800, ge=1, le=10000)
    # 儿童/婴儿票价与税费估算（国内航线公开规则近似，可按航司/政策调整）
    flight_child_ticket_factor: float = Field(default=0.5, ge=0.0, le=1.0)
    flight_infant_ticket_factor: float = Field(default=0.1, ge=0.0, le=1.0)
    flight_child_fuel_factor: float = Field(default=0.5, ge=0.0, le=1.0)
    flight_infant_fuel_factor: float = Field(default=0.0, ge=0.0, le=1.0)
    flight_child_airport_fee: int = Field(default=0, ge=0, le=1000)
    flight_infant_airport_fee: int = Field(default=0, ge=0, le=1000)
    # 国际/港澳台航线估算规则（任一航段跨境按跨境规则，实际以官方页面为准）
    flight_international_airport_fee: int = Field(default=90, ge=0, le=5000)
    flight_international_fuel_short: int = Field(default=250, ge=0, le=20000)
    flight_international_fuel_long: int = Field(default=700, ge=0, le=50000)
    flight_international_fuel_threshold_km: int = Field(default=1500, ge=1, le=20000)
    flight_international_tax_estimate: int = Field(default=120, ge=0, le=20000)
    flight_international_child_ticket_factor: float = Field(default=0.75, ge=0.0, le=1.0)
    flight_international_infant_ticket_factor: float = Field(default=0.1, ge=0.0, le=1.0)

    # AI 模拟下单核价智能体（Agent：读取票面价 → 打开官方下单页观察公开费用 → AI/规则估算）
    # 只读访问官方链接；登录页/验证码不绕过，登录后真实结算以飞猪官方页面为准
    fare_probe_enabled: bool = True
    fare_probe_on_hit_enabled: bool = True
    fare_probe_timeout_seconds: float = Field(default=8.0, ge=1.0, le=30.0)
    fare_probe_cache_ttl_seconds: int = Field(default=900, ge=0, le=86400)
    fare_probe_max_page_chars: int = Field(default=6000, ge=200, le=50000)
    fare_probe_rate_limit_per_minute: int = Field(default=6, ge=1, le=1000)

    # 数据源健康度与熔断（W3 创新点 15）：连续失败 / 窗口失败率触发 open，退避按巡检周期 1×/2×/4×
    source_health_enabled: bool = True
    source_health_failure_threshold: int = Field(default=3, ge=1, le=100)
    source_health_failure_rate_threshold: float = Field(default=0.5, gt=0.0, le=1.0)
    source_health_window_size: int = Field(default=10, ge=1, le=1000)
    source_health_window_min_samples: int = Field(default=4, ge=1, le=1000)
    source_health_max_backoff_factor: float = Field(default=4.0, ge=1.0, le=64.0)
    # 可选：数据源熔断异常的管理员专用 Webhook（仅管理员告警，不下发给用户端）
    source_health_alert_webhook_url: str | None = None

    # 等待洞察 / What-if（W3 创新点 12）
    wait_insight_enabled: bool = True
    wait_insight_history_days: int = Field(default=14, ge=1, le=90)
    wait_insight_no_hit_hours: float = Field(default=24.0, ge=1.0, le=720.0)
    wait_insight_pre_departure_days: int = Field(default=2, ge=0, le=14)

    # 免打扰时段（本地时间小时；如 23 → 7 表示 23:00–07:00 不推新卡，继续蹲守）
    quiet_hours_start: int | None = Field(default=None, ge=0, le=23)
    quiet_hours_end: int | None = Field(default=None, ge=0, le=23)

    # 管理员端口令（管理员端接口与 WebSocket 凭此鉴权；用户端凭匿名用户口令）
    admin_token: str = Field(default="wingwatch-admin", min_length=1, max_length=200)
    # 可选具名管理员令牌映射："alice:token1,bob:token2"（仅用于操作归属审计；建议同时启用 TOTP）
    admin_operator_tokens: str | None = None
    # 可选管理员 TOTP 动态口令（Base32 密钥，RFC 6238；配置后登录/WS 需附 6 位动态码）
    admin_totp_secret: str | None = None
    admin_totp_window: int = Field(default=1, ge=0, le=5)
    admin_auth_failure_limit_per_minute: int = Field(default=10, ge=1, le=10_000)
    # 可选：回执审计链 HMAC-SHA256 签名密钥。配置后每条链锚点附带签名，
    # 即使数据库被整体重写，没有密钥也无法伪造合法签名链（不配置时保持旧 sha256 行为）。
    audit_chain_hmac_key: str | None = None
    # 可选：上一代审计链 HMAC 密钥（密钥轮换过渡期：旧签名校验通过后用新密钥重签）
    audit_chain_hmac_key_previous: str | None = None

    # 限流（每 IP 每分钟）：LLM 解析/改单、匿名注册、用户主动查询真实价
    llm_rate_limit_per_minute: int = Field(default=30, ge=1, le=10_000)
    register_rate_limit_per_minute: int = Field(default=10, ge=1, le=10_000)
    real_poll_rate_limit_per_minute: int = Field(default=3, ge=1, le=10_000)
    # 认证失败独立限流（每 IP 每分钟）：阻断管理员/用户口令在线暴力尝试
    auth_failure_limit_per_minute: int = Field(default=20, ge=1, le=10_000)

    # 服务端离线语音转文字（后端服务器 Windows System.Speech，零联网/零新增依赖；Linux 服务器/容器禁用并回退浏览器 Web Speech API）：
    # 浏览器仅录制短 WAV 上传到后端服务，临时文件在请求结束前删除，不落库、不上传云端
    voice_local_asr_enabled: bool = True
    voice_local_asr_timeout_seconds: float = Field(default=20.0, ge=1.0, le=120.0)
    voice_local_asr_max_seconds: float = Field(default=15.0, ge=1.0, le=60.0)
    voice_local_asr_max_bytes: int = Field(default=2_000_000, ge=10_000, le=20_000_000)
    voice_rate_limit_per_minute: int = Field(default=12, ge=1, le=10_000)

    # AI 成本护栏：单用户每日云端 AI 调用上限与 token 上限（0 表示不限制；超限自动拒绝并提示改用本地能力）
    ai_daily_cloud_call_limit: int = Field(default=200, ge=0, le=100_000)
    ai_daily_cloud_token_limit: int = Field(default=0, ge=0, le=100_000_000)
    # 可选：云端模型每百万 token 单价（美元），用于管理端估算成本；均留空/0 时只统计 token、不估算金额
    ai_price_prompt_per_mtok: float = Field(default=0.0, ge=0.0, le=10_000.0)
    ai_price_completion_per_mtok: float = Field(default=0.0, ge=0.0, le=10_000.0)

    # 免 Key / 复用已有 Key 的公开数据源（v4.5）：机场目录/时区、Open-Meteo、NOAA 航空气象、
    # OpenSky 匿名航班状态、高德 Web 服务扩展、汇率、节假日、GOV.UK 旅行建议。全部可独立关闭并自动降级。
    public_data_enabled: bool = True
    public_data_timeout_seconds: float = Field(default=5.0, ge=0.5, le=60.0)
    public_data_cache_ttl_seconds: float = Field(default=600.0, ge=0.0, le=86400.0)
    public_data_rate_limit_per_minute: int = Field(default=60, ge=1, le=10_000)
    open_meteo_enabled: bool = True
    noaa_weather_enabled: bool = True
    opensky_enabled: bool = True
    amap_web_enabled: bool = True
    fx_rates_enabled: bool = True
    holidays_enabled: bool = True
    travel_advisories_enabled: bool = True

    # Web Push（VAPID，RFC 8291/8292）：未显式配置密钥时首次启动自动生成并持久化到数据库（适合自托管演示）
    web_push_enabled: bool = True
    web_push_vapid_subject: str = Field(default="mailto:wingwatch@example.invalid", max_length=256)
    web_push_vapid_public_key: str | None = None
    web_push_vapid_private_key: str | None = None
    web_push_ttl_seconds: int = Field(default=3600, ge=0, le=2419200)
    web_push_timeout_seconds: float = Field(default=5.0, ge=1.0, le=60.0)

    # 可选：真实推送 Webhook（群机器人/自建网关）。为空则只走 WebSocket + 页面内/系统通知
    notify_webhook_url: str | None = None
    notify_wecom_webhook_url: str | None = None
    notify_dingtalk_webhook_url: str | None = None
    notify_bark_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE), env_file_encoding="utf-8", extra="ignore"
    )

    @property
    def admin_totp_configured(self) -> bool:
        return bool(normalize_totp_secret(self.admin_totp_secret))

    @field_validator("log_level")
    @classmethod
    def _normalize_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("LOG_LEVEL 必须是 DEBUG/INFO/WARNING/ERROR/CRITICAL 之一")
        return normalized

    @field_validator("admin_totp_secret")
    @classmethod
    def _normalize_admin_totp(cls, value: str | None) -> str | None:
        if value is None or not str(value).strip():
            return None
        normalized = normalize_totp_secret(value)
        if not normalized:
            raise ValueError("ADMIN_TOTP_SECRET 必须是合法 Base32 密钥")
        return normalized

    @field_validator("trusted_proxies")
    @classmethod
    def _normalize_trusted_proxies(cls, value: str) -> str:
        try:
            return validate_trusted_proxies(value)
        except ValueError as exc:
            raise ValueError("TRUSTED_PROXIES 必须是逗号分隔的合法 IP 或 CIDR") from exc

    @model_validator(mode="after")
    def _validate_cross_fields(self) -> "Settings":
        if (self.quiet_hours_start is None) != (self.quiet_hours_end is None):
            raise ValueError("QUIET_HOURS_START 与 QUIET_HOURS_END 必须同时配置或同时留空")
        if self.source_health_window_min_samples > self.source_health_window_size:
            raise ValueError(
                "SOURCE_HEALTH_WINDOW_MIN_SAMPLES 不能大于 SOURCE_HEALTH_WINDOW_SIZE"
            )
        if self.env.lower() in ("prod", "production") and self.admin_token in {
            "wingwatch-admin",
            "wait4you-admin",
        }:
            raise ValueError("生产环境禁止使用默认 ADMIN_TOKEN，请先设置强口令")
        if bool(self.web_push_vapid_public_key) != bool(self.web_push_vapid_private_key):
            raise ValueError(
                "WEB_PUSH_VAPID_PUBLIC_KEY 与 WEB_PUSH_VAPID_PRIVATE_KEY 必须同时配置或同时留空"
            )
        return self


@lru_cache
def get_settings() -> Settings:
    """进程级单例配置。"""
    return Settings()
