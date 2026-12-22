"""真实数据源非 CI 探活脚本：手动/定时检查 FlyAI 输出是否仍可解析。

用法（backend/ 目录）：
    python -X utf8 scripts/live_probe.py --origin 福州 --destination 成都 --date 2027-02-14
    python -X utf8 scripts/live_probe.py --loop --interval-seconds 21600
默认一次运行，失败返回非零退出码；输出仅含脱敏摘要（不包含任何密钥/完整原始响应）。
定时探活默认关闭，可在服务器计划任务或 GitHub Actions 手动 workflow 中启用。
"""

from __future__ import annotations

import argparse
import json
import sys
import time

from app.config import get_settings
from app.services.real_flight import FlyAISource


def summarize_flights(flights: list[dict] | None, *, parse_failures: int = 0) -> dict:
    items = flights or []
    prices = [int(item.get("price") or 0) for item in items if int(item.get("price") or 0) > 0]
    return {
        "ok": bool(items),
        "returned": len(items),
        "min_price": min(prices) if prices else None,
        "parse_failures": int(parse_failures),
    }


def _run_once(source: FlyAISource, origin: str, dest: str, date: str, *, as_json: bool) -> int:
    flights = source.search_flights(origin, dest, date)
    summary = {
        "source": "flyai",
        "origin": origin,
        "destination": dest,
        "date": date,
        **summarize_flights(flights, parse_failures=source.parse_failures),
    }
    if as_json:
        print(json.dumps(summary, ensure_ascii=False))
    else:
        status = "OK" if summary["ok"] else "FAIL"
        print(
            f"[{status}] {origin}->{dest} {date}: returned={summary['returned']} "
            f"min_price={summary['min_price']} parse_failures={summary['parse_failures']}"
        )
    return 0 if summary["ok"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch real flight source live probe")
    parser.add_argument("--origin", default="福州")
    parser.add_argument("--destination", default="成都")
    parser.add_argument("--date", default="2027-02-14")
    parser.add_argument("--cli", default="", help="FlyAI CLI 路径（默认读取配置）")
    parser.add_argument("--timeout", type=float, default=45.0)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--loop", action="store_true", help="持续定时探活（默认关闭，一次运行）")
    parser.add_argument("--interval-seconds", type=float, default=21600.0)
    args = parser.parse_args(argv)
    settings = get_settings()
    source = FlyAISource(args.cli or settings.flyai_cli_path, timeout_seconds=args.timeout)
    while True:
        code = _run_once(source, args.origin, args.destination, args.date, as_json=args.json)
        if not args.loop:
            return code
        time.sleep(max(60.0, float(args.interval_seconds)))


if __name__ == "__main__":
    raise SystemExit(main())
