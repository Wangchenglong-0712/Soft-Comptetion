"""本地 HTTPS 证书、可信代理 IP 解析与反向代理限流测试。"""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from starlette.requests import Request

from app.api.deps import enforce_rate_limit
from app.services.client_ip import resolve_client_ip, validate_trusted_proxies
from app.services.rate_limit import RateLimiter
from scripts.gen_dev_cert import generate_dev_cert


def _request(peer: str, xff: str | None = None) -> Request:
    headers = [(b"x-forwarded-for", xff.encode())] if xff else []
    return Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/",
            "headers": headers,
            "client": (peer, 12345),
            "server": ("127.0.0.1", 8000),
            "scheme": "http",
            "query_string": b"",
            "root_path": "",
        }
    )


def test_resolve_client_ip_only_trusts_configured_proxies():
    assert resolve_client_ip("203.0.113.9", "1.2.3.4", "") == "203.0.113.9"
    assert resolve_client_ip("203.0.113.9", "1.2.3.4", "10.0.0.0/8") == "203.0.113.9"
    assert (
        resolve_client_ip("10.0.0.5", "198.51.100.7, 10.0.0.5", "10.0.0.0/8")
        == "198.51.100.7"
    )
    # 多级可信代理：从右往左跳过可信跳点
    assert (
        resolve_client_ip("10.0.0.5", "198.51.100.7, 10.0.0.8, 10.0.0.5", "10.0.0.0/8")
        == "198.51.100.7"
    )
    # 非法 XFF 不透传，回退到对端/最近合法跳点
    assert resolve_client_ip("10.0.0.5", "not-an-ip", "10.0.0.0/8") == "10.0.0.5"
    with pytest.raises(ValueError):
        validate_trusted_proxies("bad-cidr")


def test_rate_limit_buckets_use_real_client_ip_behind_trusted_proxy():
    limiter = RateLimiter(session_factory=None, backend="memory")
    rt = SimpleNamespace(
        rate_limiter=limiter,
        settings=SimpleNamespace(trusted_proxies="10.0.0.0/8"),
    )
    # 同一代理转发两个不同客户端：各自独立桶，不会互相挤占
    enforce_rate_limit(_request("10.0.0.5", "198.51.100.1"), rt, "t", limit=1)
    enforce_rate_limit(_request("10.0.0.5", "198.51.100.2"), rt, "t", limit=1)
    with pytest.raises(Exception) as exc:
        enforce_rate_limit(_request("10.0.0.5", "198.51.100.1"), rt, "t", limit=1)
    assert getattr(exc.value, "status_code", None) == 429

    # 未配置可信代理时，伪造 XFF 无法绕过按对端 IP 限流
    limiter2 = RateLimiter(session_factory=None, backend="memory")
    rt2 = SimpleNamespace(
        rate_limiter=limiter2,
        settings=SimpleNamespace(trusted_proxies=""),
    )
    enforce_rate_limit(_request("10.0.0.5", "198.51.100.1"), rt2, "t", limit=1)
    with pytest.raises(Exception) as exc2:
        enforce_rate_limit(_request("10.0.0.5", "198.51.100.2"), rt2, "t", limit=1)
    assert getattr(exc2.value, "status_code", None) == 429


def test_generate_dev_cert_contains_localhost_and_lan_san(tmp_path):
    result = generate_dev_cert(tmp_path, host_ips=["192.168.50.10"], days=30)
    assert result["cert"].endswith("dev.crt")
    assert result["key"].endswith("dev.key")
    assert "192.168.50.10" in result["ips"]
    from cryptography import x509

    cert = x509.load_pem_x509_certificate(open(result["cert"], "rb").read())
    san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert "localhost" in san.get_values_for_type(x509.DNSName)
    ips = [str(ip) for ip in san.get_values_for_type(x509.IPAddress)]
    assert "127.0.0.1" in ips and "192.168.50.10" in ips
