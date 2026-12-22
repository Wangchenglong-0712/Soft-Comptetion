"""生成本地 HTTPS 开发证书（自签名，SAN 包含 localhost / 127.0.0.1 / 本机局域网 IP）。

用法（backend/ 目录）：
    python -X utf8 scripts/gen_dev_cert.py --host-ip 192.168.1.20
默认输出：backend/data/certs/dev.crt 与 dev.key（data/ 已 gitignore）。

说明：自签名证书不会被手机自动信任；手机访问 HTTPS 前需手动安装/信任该证书，
或使用受信任的反向代理证书。仅用于局域网演示，不要用于公网生产。
"""

from __future__ import annotations

import argparse
import ipaddress
import socket
from datetime import datetime, timedelta, timezone
from pathlib import Path


def _detect_local_ips() -> list[str]:
    ips: set[str] = {"127.0.0.1"}
    try:
        hostname = socket.gethostname()
        for info in socket.getaddrinfo(hostname, None, socket.AF_INET):
            addr = info[4][0]
            if not addr.startswith("127."):
                ips.add(addr)
    except OSError:
        pass
    try:
        probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            probe.connect(("8.8.8.8", 80))
            addr = probe.getsockname()[0]
            if addr and not addr.startswith("127."):
                ips.add(addr)
        finally:
            probe.close()
    except OSError:
        pass
    return sorted(ips)


def generate_dev_cert(
    output_dir: str | Path,
    *,
    host_ips: list[str] | None = None,
    extra_names: list[str] | None = None,
    days: int = 365,
) -> dict:
    try:
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("当前环境缺少 cryptography，无法生成开发证书") from exc

    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)
    cert_path = out / "dev.crt"
    key_path = out / "dev.key"

    ips = sorted({"127.0.0.1", "::1", *(host_ips or []), *(_detect_local_ips() if host_ips is None else [])})
    dns_names = sorted({"localhost", *(extra_names or [])})

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name(
        [
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "WingWatch Dev"),
            x509.NameAttribute(NameOID.COMMON_NAME, "WingWatch local dev"),
        ]
    )
    san_entries: list[x509.GeneralName] = [x509.DNSName(name) for name in dns_names]
    for raw_ip in ips:
        try:
            san_entries.append(x509.IPAddress(ipaddress.ip_address(raw_ip)))
        except ValueError:
            continue
    now = datetime.now(timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(minutes=5))
        .not_valid_after(now + timedelta(days=max(1, int(days))))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.SubjectAlternativeName(san_entries), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.TraditionalOpenSSL,
            encryption_algorithm=serialization.NoEncryption(),
        )
    )
    return {
        "cert": str(cert_path),
        "key": str(key_path),
        "ips": ips,
        "dns_names": dns_names,
        "not_valid_after": cert.not_valid_after_utc.isoformat(),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Generate local self-signed HTTPS cert for WingWatch")
    parser.add_argument("--output-dir", default=str(Path(__file__).resolve().parents[1] / "data" / "certs"))
    parser.add_argument("--host-ip", action="append", default=None, help="额外 SAN IP（可重复）")
    parser.add_argument("--dns-name", action="append", default=[], help="额外 SAN 域名（可重复）")
    parser.add_argument("--days", type=int, default=365)
    args = parser.parse_args(argv)
    result = generate_dev_cert(
        args.output_dir, host_ips=args.host_ip, extra_names=args.dns_name, days=args.days
    )
    print(f"cert: {result['cert']}")
    print(f"key:  {result['key']}")
    print(f"ips:  {', '.join(result['ips'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
