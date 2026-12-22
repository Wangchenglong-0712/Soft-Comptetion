"""管理员 TOTP 密钥与动态码工具（零依赖）。

用法（backend/ 目录）：
    python -X utf8 scripts/admin_totp.py generate
    python -X utf8 scripts/admin_totp.py code --secret <BASE32>

把 generate 输出的密钥写入 backend/.env 的 ADMIN_TOTP_SECRET；管理员端登录时需输入
认证器中对应的 6 位动态码（请求头 X-Admin-TOTP / WS 首帧 admin_totp）。
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.admin_auth import generate_totp_secret, totp_code


def _cmd_generate(_args: argparse.Namespace) -> int:
    secret = generate_totp_secret()
    print(f"ADMIN_TOTP_SECRET={secret}")
    print(f"current_code={totp_code(secret)}")
    return 0


def _cmd_code(args: argparse.Namespace) -> int:
    try:
        print(totp_code(args.secret))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch admin TOTP helper")
    sub = parser.add_subparsers(dest="command", required=True)
    p_gen = sub.add_parser("generate", help="生成新的 Base32 TOTP 密钥")
    p_gen.set_defaults(func=_cmd_generate)
    p_code = sub.add_parser("code", help="按当前时间生成 6 位动态码")
    p_code.add_argument("--secret", required=True)
    p_code.set_defaults(func=_cmd_code)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
