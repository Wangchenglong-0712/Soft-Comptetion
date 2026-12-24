"""密钥扫描脚本与交付清单测试（零网络、零新依赖）。"""

from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCANNER_PATH = ROOT / "backend" / "scripts" / "check_secrets.py"


def _load_scanner():
    spec = importlib.util.spec_from_file_location("check_secrets", SCANNER_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(module)
    return module


def test_secret_scanner_detects_high_confidence_tokens_without_echoing_them():
    scanner = _load_scanner()
    samples = [
        ("sk" + "-" + "A" * 24, "api_sk_key"),
        ("AKIA" + "B" * 16, "aws_access_key"),
        ("ghp" + "_" + "C" * 24, "github_token"),
        ("-----BEGIN " + "PRIVATE KEY-----", "private_key_block"),
    ]
    for token, expected_rule in samples:
        findings = scanner.scan_text(f"key = {token}\n", path="demo.txt")
        assert [item["rule"] for item in findings] == [expected_rule]
        assert token not in str(findings)

    # 占位符/示例短语不误报
    assert (
        scanner.scan_text("DEEPSEEK_API_KEY=sk-xxxxxxxxxxxxxxxx\n", path=".env.example") == []
    )
    assert scanner.scan_text("sk-" + "example" * 4, path="docs.md") == []


def test_secret_scanner_repository_is_clean():
    scanner = _load_scanner()
    findings = scanner.scan_repository(ROOT)
    assert findings == []


def test_container_and_ci_delivery_files_exist_with_single_worker_and_secret_scan():
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "FROM node:22" in dockerfile and "FROM python:3.12" in dockerfile
    assert 'VOLUME ["/app/backend/data"]' in dockerfile
    assert "uvicorn" in dockerfile and "--workers" not in dockerfile
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert "8000:8000" in compose and "wingwatch-data" in compose
    assert (ROOT / "scripts" / "start.sh").read_text(encoding="utf-8").count("uvicorn") >= 1
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "check_secrets.py" in ci and "npm audit --omit=dev" in ci
    quality = (ROOT / "scripts" / "quality.ps1").read_text(encoding="utf-8")
    assert "check_secrets.py" in quality


def test_server_production_deployment_files_enforce_https_proxy_and_single_worker():
    """服务器部署是最终形态：仅反代暴露 80/443，后端 8000 不对外，强制 HTTPS 与可信代理由配置守护。"""
    prod_compose = (ROOT / "docker-compose.prod.yml").read_text(encoding="utf-8")
    assert "8000:8000" not in prod_compose
    assert "expose:" in prod_compose and '"8000"' in prod_compose
    assert '"80:80"' in prod_compose and '"443:443"' in prod_compose
    assert "caddy:2-alpine" in prod_compose and "condition: service_healthy" in prod_compose
    assert "172.28.0.0/24" in prod_compose
    assert "env_file:" in prod_compose and ".env.production" in prod_compose

    env_prod = (ROOT / "deploy" / "env.production.example").read_text(encoding="utf-8")
    assert "ENV=production" in env_prod
    assert "REQUIRE_HTTPS=true" in env_prod
    assert "TRUSTED_PROXIES=127.0.0.1,172.28.0.0/24" in env_prod
    assert "ADMIN_TOKEN=CHANGE_ME" in env_prod

    caddy = (ROOT / "deploy" / "Caddyfile").read_text(encoding="utf-8")
    assert "reverse_proxy wingwatch:8000" in caddy and "flush_interval -1" in caddy
    nginx = (ROOT / "deploy" / "nginx.conf").read_text(encoding="utf-8")
    assert "proxy_pass http://127.0.0.1:8000" in nginx
    assert "X-Forwarded-Proto" in nginx and "Upgrade" in nginx

    service = (ROOT / "deploy" / "wingwatch.service").read_text(encoding="utf-8")
    assert "--host 127.0.0.1" in service and "--workers 1" in service
    assert "--no-proxy-headers" in service
    assert "EnvironmentFile=" in service

    guide = (ROOT / "docs" / "服务器部署.md").read_text(encoding="utf-8")
    assert "docker-compose.prod.yml" in guide and "REQUIRE_HTTPS=true" in guide
    assert "局域网" in guide and "模拟服务器运行" in guide

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "X-Forwarded-Proto" in dockerfile  # 健康检查兼容 REQUIRE_HTTPS=true


def test_android_client_prefers_configured_server_and_keeps_lan_only_as_demo_fallback():
    gradle = (ROOT / "android" / "app" / "build.gradle.kts").read_text(encoding="utf-8")
    assert "buildConfig = true" in gradle
    assert "wingwatch.serverUrl" in gradle and "DEFAULT_SERVER_URL" in gradle
    discovery = (
        ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "wingwatch" / "app" / "ServerDiscovery.kt"
    ).read_text(encoding="utf-8")
    assert "defaultServerUrl" in discovery
    assert "normalizeServerUrl" in discovery
    assert "局域网演示服务" in discovery and "模拟服务器运行" in discovery
    activity = (
        ROOT / "android" / "app" / "src" / "main" / "java" / "com" / "wingwatch" / "app" / "MainActivity.kt"
    ).read_text(encoding="utf-8")
    assert "BuildConfig.DEFAULT_SERVER_URL" in activity
    assert "connectToServer" in activity and "保存并连接" in activity
    build_script = (ROOT / "构建APK.ps1").read_text(encoding="utf-8")
    assert "-Pwingwatch.serverUrl=$ServerUrl" in build_script
