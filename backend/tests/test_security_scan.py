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
