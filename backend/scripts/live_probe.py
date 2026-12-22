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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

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


def _run_once(
    source: FlyAISource,
    origin: str,
    dest: str,
    date: str,
    *,
    as_json: bool,
    min_flights: int = 1,
    output: str = "",
) -> int:
    flights = source.search_flights(origin, dest, date)
    ok = bool(flights) and len(flights) >= max(1, int(min_flights))
    summary = {
        "source": "flyai",
        "origin": origin,
        "destination": dest,
        "date": date,
        **summarize_flights(flights, parse_failures=source.parse_failures),
        "ok": ok,
        "parse_failure_reason": getattr(source, "last_parse_failure_reason", None),
        "cli_failure_reason": getattr(source, "last_cli_failure_reason", None),
    }
    if output:
        with open(output, "w", encoding="utf-8") as handle:
            json.dump(summary, handle, ensure_ascii=False, indent=2)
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
    parser.add_argument("--min-flights", type=int, default=1, help="至少返回多少条航班才算成功")
    parser.add_argument("--output", default="", help="可选：把脱敏结果写入 JSON 文件")
    parser.add_argument("--loop", action="store_true", help="持续定时探活（默认关闭，一次运行）")
    parser.add_argument("--interval-seconds", type=float, default=21600.0)
    args = parser.parse_args(argv)
    settings = get_settings()
    source = FlyAISource(
        args.cli or settings.flyai_cli_path,
        timeout_seconds=args.timeout,
        retries=settings.flyai_retries,
    )
    while True:
        code = _run_once(
            source,
            args.origin,
            args.destination,
            args.date,
            as_json=args.json,
            min_flights=args.min_flights,
            output=args.output,
        )
        if not args.loop:
            return code
        time.sleep(max(60.0, float(args.interval_seconds)))


if __name__ == "__main__":
    raise SystemExit(main())
