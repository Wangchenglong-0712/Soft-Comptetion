"""应用配置：从环境变量 / .env 加载；密钥绝不硬编码、绝不入库。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置项。"""

    app_name: str = "wait4you"
    env: str = "dev"
    # 后台清扫器（卡片超时/有效期/提醒/等待洞察）；测试可关闭以保证内存库单连接下的确定性
    background_sweeper_enabled: bool = True
    # 相对 backend/ 运行目录；*.db 已在 .gitignore 中
    database_url: str = "sqlite:///data/wait4you.db"

    # DeepSeek（委托单解析用，W2 接入；key 只从环境变量或 .env 读取）
    deepseek_api_key: str | None = None
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_timeout_seconds: float = 8.0

    # 高德开放平台（W5 真实公共 API 点缀预留）
    gaode_api_key: str | None = None

    # 真实盯票（飞猪 FlyAI CLI，dasai 环境内全局 npm 包）
    real_flight_enabled: bool = False
    real_flight_interval_seconds: float = 1800.0
    flyai_cli_path: str = "C:/miniconda3/envs/dasai/flyai.cmd"

    # 数据源健康度与熔断（W3 创新点 15）：连续失败 / 窗口失败率触发 open，退避按巡检周期 1×/2×/4×
    source_health_enabled: bool = True
    source_health_failure_threshold: int = 3
    source_health_failure_rate_threshold: float = 0.5
    source_health_window_size: int = 10
    source_health_window_min_samples: int = 4
    source_health_max_backoff_factor: float = 4.0
    # 可选：数据源熔断异常的管理员专用 Webhook（仅管理员告警，不下发给用户端）
    source_health_alert_webhook_url: str | None = None

    # 等待洞察 / What-if（W3 创新点 12）
    wait_insight_enabled: bool = True
    wait_insight_history_days: int = 14
    wait_insight_no_hit_hours: float = 24.0
    wait_insight_pre_departure_days: int = 2

    # 免打扰时段（本地时间小时；如 23 → 7 表示 23:00–07:00 不推新卡，继续蹲守）
    quiet_hours_start: int | None = None
    quiet_hours_end: int | None = None

    # 管理员端口令（管理员端接口与 WebSocket 凭此鉴权；用户端凭匿名用户口令）
    admin_token: str = "wait4you-admin"

    # 限流（每 IP 每分钟）：LLM 解析/改单、匿名注册、用户主动查询真实价
    llm_rate_limit_per_minute: int = 30
    register_rate_limit_per_minute: int = 10
    real_poll_rate_limit_per_minute: int = 3

    # 可选：真实推送 Webhook（群机器人/自建网关）。为空则只走 WebSocket + 页面内/系统通知
    notify_webhook_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    """进程级单例配置。"""
    return Settings()
