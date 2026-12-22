"""启动自检与配置告警（不泄露任何密钥/口令明文）。"""

from __future__ import annotations

import re
from pathlib import Path

_DB_SECRET_RE = re.compile(r"(://[^:/@]+):[^@]*@")


def sanitize_database_url(url: str) -> str:
    """日志/就绪接口用的数据库地址脱敏：隐藏密码。"""
    return _DB_SECRET_RE.sub(r"\1:***@", str(url or ""))


def collect_config_warnings(settings) -> list[str]:
    """返回不影响进程存活、但部署/日常使用需要关注的配置告警。"""
    warnings: list[str] = []
    # 兼容更名前旧默认口令，仍按“默认口令”告警
    if settings.admin_token in {"wingwatch-admin", "wait4you-admin"}:
        warnings.append("ADMIN_TOKEN 仍为默认值，部署或公网访问前请修改")
    if not settings.real_flight_enabled:
        warnings.append("REAL_FLIGHT_ENABLED=false：用户端真实查价/真实巡检不会工作")
    else:
        if not Path(settings.flyai_cli_path).exists():
            warnings.append(f"未找到 FlyAI CLI：{settings.flyai_cli_path}")
        if not settings.notify_webhook_url:
            warnings.append(
                "未配置 NOTIFY_WEBHOOK_URL：手机页面关闭时无法收到决策卡/出行提醒外推"
            )
    if settings.env.lower() in ("prod", "production") and not settings.log_json:
        warnings.append("生产环境建议设置 LOG_JSON=true 便于结构化日志采集")
    if settings.env.lower() in ("prod", "production") and str(settings.database_url).startswith("sqlite"):
        warnings.append(
            "SQLite + 内存限流/WS/后台任务仅支持单进程部署，请勿使用多 worker；生产建议改用外部数据库与独立调度"
        )
    if settings.env.lower() in ("prod", "production") and not settings.audit_chain_hmac_key:
        warnings.append("生产环境建议配置 AUDIT_CHAIN_HMAC_KEY，防止数据库被重写后伪造审计链")
    if (settings.feishu_app_id or settings.feishu_verification_token) and not settings.feishu_encrypt_key:
        warnings.append(
            "飞书回调未配置 FEISHU_ENCRYPT_KEY：仅校验 verification token，生产环境建议启用签名校验与加密事件"
        )
    if settings.env.lower() in ("prod", "production") and not (
        settings.feishu_verification_token or settings.feishu_encrypt_key
    ):
        warnings.append("生产环境飞书回调未配置验签 token/Encrypt Key：回调接口会拒绝请求（fail-closed）")
    if settings.generic_adapter_enabled and not settings.generic_adapter_secret:
        warnings.append("GENERIC_ADAPTER_ENABLED=true 但未配置 GENERIC_ADAPTER_SECRET：通用签名入站适配器保持禁用")
    return warnings
