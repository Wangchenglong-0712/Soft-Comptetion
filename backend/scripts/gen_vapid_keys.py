"""生成 Web Push VAPID P-256 密钥对（零新依赖）。

用法（backend/ 目录）：
    python -X utf8 scripts/gen_vapid_keys.py

把输出写入 backend/.env 的 WEB_PUSH_VAPID_PUBLIC_KEY / WEB_PUSH_VAPID_PRIVATE_KEY。
若不配置，服务会在首次启动时自动生成并持久化到 web_push_keys 表（适合自托管演示）。
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.web_push import generate_vapid_keypair


def main() -> int:
    public_key, private_key = generate_vapid_keypair()
    print(f"WEB_PUSH_VAPID_PUBLIC_KEY={public_key}")
    print(f"WEB_PUSH_VAPID_PRIVATE_KEY={private_key}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
