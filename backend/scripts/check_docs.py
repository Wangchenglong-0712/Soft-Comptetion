"""文档口径一致性检查（纳入质量门禁与 CI）。

校验内容：
- 迁移最新版本与代码 `app.migrations.LATEST_VERSION` 一致，且 README/环境说明/计划书/工程化/一页纸写有该版本；
- 后端实际收集测试数（`pytest --collect-only -q`）与前端 Node 单测数（`frontend/tests/*.test.mjs`）在主要文档中一致；
- 新能力/新配置（Web Push、管理员 TOTP/会话、强制 HTTPS、离线审计锚点、迁移回滚、备份演练、AI 离线评测/配额、
  多品类 Mock、恢复码轮换等）在对应文档与 `.env.example` 中有记录；
- 禁止陈旧表述（旧测试基线、旧迁移“最新”、已修复限制被继续写成未完成等）。
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.migrations import LATEST_VERSION  # noqa: E402

FRONTEND_TEST_DIR = REPO_ROOT / "frontend" / "tests"

REQUIRED_DOCS = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "环境说明.txt",
    REPO_ROOT / "docs" / "项目计划书.md",
    REPO_ROOT / "docs" / "工程化说明.md",
    REPO_ROOT / "docs" / "演示与验收.md",
    REPO_ROOT / "docs" / "隐私说明.md",
    REPO_ROOT / "docs" / "一页纸介绍.md",
    REPO_ROOT / "docs" / "智能体架构.md",
    REPO_ROOT / "docs" / "评审速览.md",
    REPO_ROOT / "backend" / ".env.example",
]

# 每个文档必须出现的关键能力/配置词（宽泛但可防止回退遗漏）
REQUIRED_TERMS: dict[str, list[str]] = {
    "README.md": [
        "Web Push", "TOTP", "锚点", "回滚", "多品类", "离线 AI 评测",
        "AI_DAILY_CLOUD_CALL_LIMIT", "支付回执", "未命中诊断", "通知通道自检",
        "webcal", "ADMIN_OPERATOR_TOKENS", "Docker", "notification_channel_events",
        "export_ai_feedback", "audit_python_deps", "useDataCenter",
        "admin_sessions", "ww-shell-4.11", "rate_limit_events", "0023_admin_sessions",
        "0024_ai_token_usage", "AI_DAILY_CLOUD_TOKEN_LIMIT", "AI_PRICE_PROMPT_PER_MTOK",
        "等待成绩单", "wait-recap", "AlarmManager", "后台周期同步",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问",
        "AI 可逆小代办", "每周等待复盘", "ai_autonomy",
    ],
    "环境说明.txt": [
        "Web Push", "TOTP", "REQUIRE_HTTPS", "anchor_audit_chain", "backup_drill",
        "eval_ai", "回滚", "多品类", "AI_DAILY_CLOUD_CALL_LIMIT",
        "NOTIFY_WECOM_WEBHOOK_URL", "ADMIN_OPERATOR_TOKENS", "webcal",
        "0021_notification_channel_events", "0023_admin_sessions", "0024_ai_token_usage",
        "AI_DAILY_CLOUD_TOKEN_LIMIT", "AI_PRICE_PROMPT_PER_MTOK", "export_ai_feedback",
        "audit_python_deps", "admin_sessions", "ww-shell-4.11", "rate_limit_events",
        "等待成绩单", "wait-recap",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问",
        "AI 可逆小代办", "每周等待复盘", "ai_autonomy",
        "AI_WATCH_ENABLED", "AI_AUTO_ACTIONS_ENABLED",
    ],
    "项目计划书.md": [
        "第二十一章", "第二十二章", "第二十四章", "Web Push", "TOTP", "锚点", "回滚", "多品类",
        "AI 离线评测", "未命中诊断", "webcal", "ADMIN_OPERATOR_TOKENS", "ww-ai-eval-v3",
        "last_event", "export_ai_feedback", "audit_python_deps", "useDataCenter",
        "admin_sessions", "ww-shell-4.11", "rate_limit_events", "0023_admin_sessions",
        "0024_ai_token_usage", "AI_DAILY_CLOUD_TOKEN_LIMIT", "等待成绩单", "wait-recap",
        "BackgroundSync", "AlarmManager",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问",
        "AI 可逆小代办", "每周等待复盘", "ai_autonomy",
    ],
    "工程化说明.md": [
        "Web Push", "离线锚点", "回滚", "文档一致性", "TOTP", "备份恢复演练",
        "check_secrets", "未命中诊断", "webcal", "12 步", "OSV",
        "notification_channel_events", "export_ai_feedback", "useDataCenter",
        "admin_sessions", "offlineSnapshot", "rate_limit_events", "0023_admin_sessions",
        "0024_ai_token_usage", "AI_DAILY_CLOUD_TOKEN_LIMIT", "等待成绩单", "wait-recap",
        "BackgroundSync", "AlarmManager",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问",
        "AI 可逆小代办", "每周等待复盘", "ai_autonomy",
    ],
    "演示与验收.md": [
        "Web Push", "多品类", "恢复码", "支付回执", "eval_ai", "backup_drill",
        "未命中诊断", "通知通道自检", "系统日历订阅", "export_ai_feedback",
        "audit_python_deps", "离线条", "admin/logout", "ww-shell-4.11",
        "等待成绩单", "wait-recap",
        "AI 值守站会", "AI 策略师", "AI 购买顾问", "AI 可逆小代办", "每周等待复盘",
    ],
    "隐私说明.md": [
        "Web Push", "恢复码", "会话令牌", "锚点", "延迟事件",
        "未命中诊断", "日历只读订阅", "admin_action_logs",
        "notification_channel_events", "export_ai_feedback",
        "ww_offline_snapshot_v1", "admin_sessions", "admin_totp_counters",
        "0024_ai_token_usage", "token",
        "AI 值守回合", "AI 可逆小代办", "ai_watch_logs", "ai_strategy_proposals", "ai_auto_actions",
    ],
    "一页纸介绍.md": [
        "Web Push", "TOTP", "锚点", "多品类", "回滚", "离线 AI 评测",
        "v4.6", "v4.7", "v4.9", "未命中诊断", "webcal", "0021_notification_channel_events",
        "0023_admin_sessions", "0024_ai_token_usage", "AI_DAILY_CLOUD_TOKEN_LIMIT",
        "等待成绩单", "wait-recap", "AlarmManager", "后台周期同步",
        "admin_sessions", "ww-shell-4.11",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问",
        "AI 可逆小代办", "每周等待复盘", "ai_autonomy",
    ],
    "智能体架构.md": [
        "AI_DAILY_CLOUD_CALL_LIMIT", "eval_ai", "离线评测", "护栏",
        "ww-ai-eval-v3", "proposal_feedback", "heldout", "export_ai_feedback",
    ],
    "评审速览.md": [
        "等待成绩单", "0024_ai_token_usage", "pilot_metrics", "88 个测试文件",
        "明确边界", "不代付",
        "0025_ai_watch_director", "AI 值守回合", "AI 策略师", "AI 购买顾问", "AI 可逆小代办",
    ],
}

ENV_REQUIRED_KEYS = [
    "ALLOW_MULTI_WORKER",
    "REQUIRE_HTTPS",
    "ADMIN_TOTP_SECRET",
    "ADMIN_TOTP_WINDOW",
    "ADMIN_OPERATOR_TOKENS",
    "ADMIN_AUTH_FAILURE_LIMIT_PER_MINUTE",
    "AUDIT_CHAIN_HMAC_KEY_PREVIOUS",
    "AI_DAILY_CLOUD_CALL_LIMIT",
    "AI_DAILY_CLOUD_TOKEN_LIMIT",
    "AI_PRICE_PROMPT_PER_MTOK",
    "AI_PRICE_COMPLETION_PER_MTOK",
    "WEB_PUSH_ENABLED",
    "WEB_PUSH_VAPID_SUBJECT",
    "WEB_PUSH_VAPID_PUBLIC_KEY",
    "WEB_PUSH_VAPID_PRIVATE_KEY",
    "WEB_PUSH_TTL_SECONDS",
    "FLYAI_TIMEOUT_SECONDS",
    "FLYAI_RETRIES",
    "FLYAI_PARSE_FAILURE_ALERT_THRESHOLD",
    "NOTIFY_WECOM_WEBHOOK_URL",
    "NOTIFY_DINGTALK_WEBHOOK_URL",
    "NOTIFY_BARK_URL",
    "AI_WATCH_ENABLED",
    "AI_WATCH_MIN_INTERVAL_MINUTES",
    "AI_WATCH_NOTIFY_COOLDOWN_MINUTES",
    "AI_WATCH_PRICE_DROP_NOTIFY_PCT",
    "AI_WATCH_MAX_ORDERS_PER_TICK",
    "AI_AUTO_ACTIONS_ENABLED",
]

FORBIDDEN_STALE_PHRASES = [
    "522",
    "487",
    "609",
    "前端 5 项",
    "前端 **5** 项",
    "73 个测试文件",
    "74 个测试文件",
    "73 文件",
    "74 文件",
    "30 passed",
    "35 项",
    "31 条",
    "ww-ai-eval-v2",
    "评测集 v2",
    "评测集v2",
    "用例集 v2",
    "11 步",
    "语音转文字未实现",
    "未实现管理员/用户口令校验独立限流",
    "迁移最新 `0015",
    "迁移至 `0015_offer_duration_columns`",
    "无自动调度",
    "无备份恢复演练",
    "审计链离线链头归档脚本未提供",
    "通用 `InteractionAdapter` 契约未抽象",
    "语音转文字入口**",
]


def count_backend_tests() -> int:
    """通过 pytest --collect-only 统计真实收集测试数（参数化展开后）。"""
    try:
        proc = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                "-m",
                "pytest",
                "--collect-only",
                "-q",
                "-p",
                "no:cacheprovider",
            ],
            cwd=str(BACKEND_ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
        )
        match = re.search(r"(\d+)\s+tests?\s+collected", proc.stdout or "")
        if match:
            return int(match.group(1))
    except Exception:  # noqa: BLE001  # 收集失败时回退静态解析
        pass
    import ast

    total = 0
    for path in sorted((BACKEND_ROOT / "tests").glob("test_*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        total += sum(
            1
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and node.name.startswith("test_")
        )
    return total


def count_frontend_tests() -> int:
    total = 0
    for path in sorted(FRONTEND_TEST_DIR.glob("*.test.mjs")):
        source = path.read_text(encoding="utf-8-sig")
        total += len(re.findall(r"^test\(", source, flags=re.M))
    return total


def run_checks() -> list[str]:
    errors: list[str] = []
    for path in REQUIRED_DOCS:
        if not path.exists():
            errors.append(f"缺少文档: {path.relative_to(REPO_ROOT)}")
    if errors:
        return errors

    backend_tests = count_backend_tests()
    frontend_tests = count_frontend_tests()
    print(f"[check_docs] backend tests={backend_tests}, frontend tests={frontend_tests}, latest={LATEST_VERSION}")

    texts = {
        path.name: path.read_text(encoding="utf-8-sig")
        for path in REQUIRED_DOCS
        if path.exists()
    }
    # 真实场景验证证据目录：只校验模板/隐私说明存在且不包含伪造数据声明；不要求放入真实数据
    evidence_readme = REPO_ROOT / "docs" / "evidence" / "README.md"
    if not evidence_readme.exists():
        errors.append("缺少文档: docs/evidence/README.md")
    else:
        evidence_text = evidence_readme.read_text(encoding="utf-8-sig")
        for term in ("不要提交", "pilot_sessions_template.csv", "pilot_metrics.py"):
            if term not in evidence_text:
                errors.append(f"docs/evidence/README.md: 缺少关键内容「{term}」")
        template = REPO_ROOT / "docs" / "evidence" / "pilot_sessions_template.csv"
        if not template.exists():
            errors.append("缺少模板: docs/evidence/pilot_sessions_template.csv")
    # 主要口径文档必须写当前测试基线与最新迁移版本
    for name in ("README.md", "环境说明.txt", "项目计划书.md", "工程化说明.md", "演示与验收.md", "一页纸介绍.md"):
        text = texts.get(name, "")
        if str(backend_tests) not in text:
            errors.append(f"{name}: 未包含当前后端测试基线 {backend_tests}")
        if str(frontend_tests) not in text:
            errors.append(f"{name}: 未包含当前前端测试基线 {frontend_tests}")
    for name in ("README.md", "环境说明.txt", "项目计划书.md", "工程化说明.md", "一页纸介绍.md"):
        if LATEST_VERSION not in texts.get(name, ""):
            errors.append(f"{name}: 未包含最新迁移版本 {LATEST_VERSION}")
    # 能力/配置关键词
    for name, terms in REQUIRED_TERMS.items():
        text = texts.get(name, "")
        for term in terms:
            if term not in text:
                errors.append(f"{name}: 缺少关键内容「{term}」")
    # .env.example 新配置项
    env_text = texts.get(".env.example", "")
    for key in ENV_REQUIRED_KEYS:
        if key not in env_text:
            errors.append(f"backend/.env.example: 缺少配置项 {key}")
    # 陈旧表述（含旧前端测试基线的数字边界匹配，避免误伤 19 项）
    stale_patterns = [
        r"(?<!\d)9 项\s*Node",
        r"(?<!\d)9 项单测",
        r"(?<!\d)9 项前端",
    ]
    for name, text in texts.items():
        for phrase in FORBIDDEN_STALE_PHRASES:
            if phrase in text:
                errors.append(f"{name}: 存在陈旧/矛盾表述「{phrase}」")
        for pattern in stale_patterns:
            if re.search(pattern, text):
                errors.append(f"{name}: 存在陈旧/矛盾表述「{pattern}」")
    # 测试文件数量描述：所有“X 个测试文件”都必须与真实文件数一致
    backend_file_count = len(list((BACKEND_ROOT / "tests").glob("test_*.py")))
    for name in ("README.md", "工程化说明.md", "项目计划书.md"):
        if f"{backend_file_count} 个测试文件" not in texts.get(name, ""):
            errors.append(f"{name}: 未包含后端测试文件数 {backend_file_count} 个测试文件")
    for name, text in texts.items():
        for match in re.finditer(r"(?<!\d)(\d+)\s*个测试文件", text):
            if int(match.group(1)) != backend_file_count:
                errors.append(
                    f"{name}: 测试文件数不一致（写 {match.group(1)}，实际 {backend_file_count}）"
                )
    # 新迁移必须出现在核心文档中
    for version in (
        "0018_order_poll_diagnostics",
        "0019_calendar_subscriptions",
        "0020_admin_action_logs",
        "0021_notification_channel_events",
        "0022_order_scheduler_states",
        "0023_admin_sessions",
        "0024_ai_token_usage",
        "0025_ai_watch_director",
    ):
        for name in ("README.md", "环境说明.txt", "工程化说明.md", "项目计划书.md"):
            if version not in texts.get(name, ""):
                errors.append(f"{name}: 未记录新迁移 {version}")
    # 拒绝陈旧的“当前最新迁移”口径与旧测试基线残留
    latest_patterns = [
        r"当前最新\s*`?0021_notification_channel_events`?",
        r"当前最新\s*`?0022_order_scheduler_states`?",
        r"当前最新\s*`?0023_admin_sessions`?",
        r"迁移最新\s*仍?为\s*`?0021_notification_channel_events`?",
    ]
    for name, text in texts.items():
        for pattern in latest_patterns:
            if re.search(pattern, text):
                errors.append(f"{name}: 存在陈旧迁移最新口径（{pattern}）")
    # 版本单一来源：根目录 VERSION 必须与后端包、前端 package.json、Android 默认版本一致
    version_file = REPO_ROOT / "VERSION"
    if not version_file.exists():
        errors.append("缺少根目录 VERSION 版本文件")
    else:
        expected_version = version_file.read_text(encoding="utf-8").strip()
        try:
            initializer = (BACKEND_ROOT / "app" / "__init__.py").read_text(encoding="utf-8")
            backend_version = re.search(r'__version__\s*=\s*"([^"]+)"', initializer)
            # app/__init__.py 从 VERSION 读取；这里校验 pyproject / 前端 / Android 的静态声明
            pyproject = (BACKEND_ROOT / "pyproject.toml").read_text(encoding="utf-8")
            pyproject_version = re.search(r'(?m)^version\s*=\s*"([^"]+)"', pyproject)
            package_version = json.loads(
                (REPO_ROOT / "frontend" / "package.json").read_text(encoding="utf-8")
            ).get("version")
            android_gradle = (
                REPO_ROOT / "android" / "app" / "build.gradle.kts"
            ).read_text(encoding="utf-8")
            android_match = re.search(
                r'versionName\s*=\s*providers\.gradleProperty\("versionName"\)\.orNull\s*\?:\s*"([^"]+)"',
                android_gradle,
            )
            for label, value in (
                ("backend/pyproject.toml", pyproject_version.group(1) if pyproject_version else None),
                ("frontend/package.json", package_version),
                ("android/app/build.gradle.kts", android_match.group(1) if android_match else None),
            ):
                if value != expected_version:
                    errors.append(
                        f"版本不一致：VERSION={expected_version}，{label}={value}"
                    )
            if backend_version and backend_version.group(1) != expected_version:
                errors.append(
                    f"版本不一致：VERSION={expected_version}，backend/app/__init__.py 回退版本={backend_version.group(1)}"
                )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"版本一致性检查失败: {exc}")
    return errors


def main() -> int:
    errors = run_checks()
    if errors:
        print(f"docs consistency check failed ({len(errors)} issues):", file=sys.stderr)
        for item in errors:
            print(f"  - {item}", file=sys.stderr)
        return 1
    print("docs consistency OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
