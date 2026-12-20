"""应用配置：从环境变量 / .env 加载；密钥绝不硬编码、绝不入库。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """全局配置项。"""

    app_name: str = "wait4you"
    env: str = "dev"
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

    # 免打扰时段（本地时间小时；如 23 → 7 表示 23:00–07:00 不推新卡，继续蹲守）
    quiet_hours_start: int | None = None
    quiet_hours_end: int | None = None

    # 管理员端口令（管理员端接口与 WebSocket 凭此鉴权；用户端凭匿名用户口令）
    admin_token: str = "wait4you-admin"

    # 限流（每 IP 每分钟）：LLM 解析/改单、匿名注册
    llm_rate_limit_per_minute: int = 30
    register_rate_limit_per_minute: int = 10

    # 可选：真实推送 Webhook（群机器人/自建网关）。为空则只走 WebSocket + 页面内/系统通知
    notify_webhook_url: str | None = None

    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore"
    )


@lru_cache
def get_settings() -> Settings:
    """进程级单例配置。"""
    return Settings()
