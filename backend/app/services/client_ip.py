"""客户端 IP 解析：仅信任显式配置的反向代理（TRUSTED_PROXIES，逗号分隔 IP/CIDR）。

未配置 TRUSTED_PROXIES 时永远使用 TCP 对端地址，忽略 X-Forwarded-For（防伪造绕过限流）；
配置可信代理后，从右向左跳过可信代理跳点，取第一个不可信地址作为真实客户端 IP。
"""

from __future__ import annotations

import ipaddress

IPNetwork = ipaddress.IPv4Network | ipaddress.IPv6Network


def parse_trusted_proxies(raw: str | None) -> list[IPNetwork]:
    networks: list[IPNetwork] = []
    for item in str(raw or "").replace(";", ",").split(","):
        token = item.strip()
        if not token:
            continue
        networks.append(ipaddress.ip_network(token, strict=False))
    return networks


def validate_trusted_proxies(raw: str | None) -> str:
    """配置校验：非法 IP/CIDR 直接抛 ValueError（启动即失败）。"""
    parse_trusted_proxies(raw)
    return ",".join(str(item) for item in parse_trusted_proxies(raw))


def _is_trusted(ip_text: str, networks: list[IPNetwork]) -> bool:
    try:
        addr = ipaddress.ip_address(ip_text)
    except ValueError:
        return False
    return any(addr in network for network in networks)


def request_is_https(
    scheme: str | None,
    peer_host: str | None,
    forwarded_proto: str | None,
    trusted_proxies: str | None = None,
) -> bool:
    """判断请求是否来自 HTTPS：直连看 scheme（含 TLS WebSocket 的 wss），仅信任配置代理的 X-Forwarded-Proto。"""
    if str(scheme or "").strip().lower() in {"https", "wss"}:
        return True
    peer = str(peer_host or "").strip() or "unknown"
    networks = parse_trusted_proxies(trusted_proxies)
    if not networks or not _is_trusted(peer, networks):
        return False
    proto = str(forwarded_proto or "").split(",")[0].strip().lower()
    return proto == "https"


def resolve_client_ip(
    peer_host: str | None,
    forwarded_for: str | None,
    trusted_proxies: str | None = None,
) -> str:
    peer = str(peer_host or "").strip() or "unknown"
    networks = parse_trusted_proxies(trusted_proxies)
    if not networks or not _is_trusted(peer, networks):
        return peer
    chain = [part.strip() for part in str(forwarded_for or "").split(",") if part.strip()]
    candidate = peer
    for hop in reversed(chain):
        try:
            ipaddress.ip_address(hop)
        except ValueError:
            break
        candidate = hop
        if not _is_trusted(hop, networks):
            return hop
    return candidate


__all__ = [
    "parse_trusted_proxies",
    "request_is_https",
    "resolve_client_ip",
    "validate_trusted_proxies",
]
