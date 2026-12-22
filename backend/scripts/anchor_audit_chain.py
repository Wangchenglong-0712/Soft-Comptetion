"""审计链外部锚点工具：离线导出链头快照并在之后比对（发现整库回滚/改写）。

用法（backend/ 目录）：
    python -X utf8 scripts/anchor_audit_chain.py export --output data/anchors/anchor.json
    python -X utf8 scripts/anchor_audit_chain.py verify --input data/anchors/anchor.json

说明：
- export 前会校验全部回执链；校验不通过拒绝导出；
- 配置 AUDIT_CHAIN_HMAC_KEY 时锚点附带 HMAC 签名（推荐），verify 同时校验摘要、签名与链头；
- 把导出的锚点文件保存在数据库之外（离线介质/另一台机器/CI 制品），否则无法防御整库回滚。
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import get_settings
from app.db import build_engine, make_session_factory
from app.services.audit_chain import AuditChainService


def _service() -> AuditChainService:
    settings = get_settings()
    engine = build_engine(settings.database_url)
    return AuditChainService(
        make_session_factory(engine),
        hmac_key=settings.audit_chain_hmac_key,
        hmac_key_previous=settings.audit_chain_hmac_key_previous,
    )


def _cmd_export(args: argparse.Namespace) -> int:
    service = _service()
    try:
        anchor = service.export_anchor()
    except ValueError as exc:
        print(f"anchor export failed: {exc}", file=sys.stderr)
        return 1
    output = Path(args.output) if args.output else Path("data/anchors") / (
        "audit-anchor-" + datetime.now().strftime("%Y%m%d_%H%M%S") + ".json"
    )
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(anchor, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"anchor exported: {output} (chains={len(anchor.get('entries') or [])}, "
        f"sha256={anchor.get('sha256')}, signed={bool(anchor.get('signature'))})"
    )
    return 0


def _cmd_verify(args: argparse.Namespace) -> int:
    input_path = Path(args.input)
    if not input_path.exists():
        print(f"anchor file not found: {input_path}", file=sys.stderr)
        return 2
    try:
        anchor = json.loads(input_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"anchor read failed: {exc}", file=sys.stderr)
        return 2
    result = _service().verify_anchor(anchor)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result.get("valid") else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch audit-chain anchor export/verify")
    sub = parser.add_subparsers(dest="command", required=True)
    p_export = sub.add_parser("export", help="校验并导出离线链头锚点")
    p_export.add_argument("--output", default="", help="输出文件（默认 data/anchors/audit-anchor-<ts>.json）")
    p_export.set_defaults(func=_cmd_export)
    p_verify = sub.add_parser("verify", help="用离线锚点比对当前数据库")
    p_verify.add_argument("--input", required=True, help="锚点文件路径")
    p_verify.set_defaults(func=_cmd_verify)
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
