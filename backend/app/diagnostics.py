"""启动自检与配置告警（不泄露任何密钥/口令明文）。"""

from __future__ import annotations

import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

_DB_SECRET_RE = re.compile(r"(://[^:/@]+):[^@]*@")
_WORKERS_RE = re.compile(r"^--workers(?:=|\s+)(\d+)$")


def sanitize_database_url(url: str) -> str:
    """日志/就绪接口用的数据库地址脱敏：隐藏密码。"""
    return _DB_SECRET_RE.sub(r"\1:***@", str(url or ""))


def detect_worker_count(
    argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None
) -> int:
    """从命令行参数 / 常见环境变量推断 worker 数量（默认 1）。"""
    args = list(sys.argv[1:] if argv is None else argv)
    env = os.environ if environ is None else environ
    workers = 1
    for index, item in enumerate(args):
        text = str(item).strip()
        match = _WORKERS_RE.match(text)
        if match:
            workers = max(workers, int(match.group(1)))
        elif text == "--workers" and index + 1 < len(args):
            nxt = str(args[index + 1]).strip()
            if nxt.isdigit():
                workers = max(workers, int(nxt))
    for key in ("WEB_CONCURRENCY", "UVICORN_WORKERS", "WINGWATCH_WORKERS"):
        raw = str(env.get(key) or "").strip()
        if raw.isdigit():
            workers = max(workers, int(raw))
    return workers


def enforce_single_worker(settings, *, argv: Sequence[str] | None = None, environ: Mapping[str, str] | None = None) -> int:
    """单进程约束：WS/事件总线/后台任务为进程内状态，默认拒绝多 worker 启动。"""
    workers = detect_worker_count(argv=argv, environ=environ)
    if workers > 1 and not bool(getattr(settings, "allow_multi_worker", False)):
        raise RuntimeError(
            f"检测到 {workers} 个 worker：当前 WS/事件总线/后台任务为进程内状态，"
            "默认禁止多 worker；如明确了解限制可设置 ALLOW_MULTI_WORKER=true 或迁移到外部消息/数据库方案"
        )
    return workers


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
    if str(settings.database_url).startswith("sqlite") and not bool(
        getattr(settings, "allow_multi_worker", False)
    ):
        workers = detect_worker_count()
        if workers > 1:
            warnings.append("检测到多 worker 配置，默认会被启动校验拒绝（ALLOW_MULTI_WORKER=false）")
    if not bool(getattr(settings, "require_https", False)):
        warnings.append("未强制 HTTPS（REQUIRE_HTTPS=false）：HTTP 明文传输；服务器部署请在 HTTPS 反向代理后设置 REQUIRE_HTTPS=true 与 TRUSTED_PROXIES（见 docs/服务器部署.md）")
    if settings.admin_totp_secret and not settings.admin_totp_configured:
        warnings.append("ADMIN_TOTP_SECRET 格式无效（需 Base32），动态口令未生效")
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
