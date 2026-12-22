"""轻量压测脚本：对已启动的本地服务并发读取核心接口，输出延迟分位与成功率。

用法（先启动服务并 seed 演示数据）：
    python -X utf8 scripts/load_probe.py --base-url http://127.0.0.1:8000 --requests 300 --concurrency 12
可选管理口令：--admin-token 或环境变量 WINGWATCH_ADMIN_TOKEN。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import statistics
import time

import httpx


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[index], 1)


def summarize_latencies(values: list[float]) -> dict:
    return {
        "count": len(values),
        "p50_ms": percentile(values, 50),
        "p95_ms": percentile(values, 95),
        "p99_ms": percentile(values, 99),
        "mean_ms": round(statistics.fmean(values), 1) if values else 0.0,
        "max_ms": round(max(values), 1) if values else 0.0,
    }


async def _run(args) -> dict:
    headers = {"X-Admin-Token": args.admin_token} if args.admin_token else {}
    endpoints = [
        ("GET", "/health"),
        ("GET", "/api/status"),
        ("GET", "/api/orders?limit=50"),
        ("GET", "/api/receipts?limit=30"),
        ("GET", "/api/cards"),
        ("GET", "/api/ops/outbox?limit=20"),
        ("GET", "/api/adapters"),
    ]
    limiter = asyncio.Semaphore(max(1, args.concurrency))
    latencies: list[float] = []
    statuses: dict[int, int] = {}
    errors: list[str] = []
    started = time.perf_counter()

    async with httpx.AsyncClient(base_url=args.base_url.rstrip("/"), headers=headers, timeout=30) as client:
        counter = {"n": 0}
        deadline = (
            time.perf_counter() + float(args.duration_seconds)
            if float(getattr(args, "duration_seconds", 0.0)) > 0
            else None
        )

        async def one(index: int | None = None) -> None:
            if index is None:
                index = counter["n"]
                counter["n"] += 1
            method, path = endpoints[index % len(endpoints)]
            async with limiter:
                t0 = time.perf_counter()
                try:
                    resp = await client.request(method, path)
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    latencies.append(elapsed)
                    statuses[resp.status_code] = statuses.get(resp.status_code, 0) + 1
                    if resp.status_code >= 500:
                        errors.append(f"{path} -> {resp.status_code}")
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"{path} -> {exc}")

        if deadline is not None:

            async def worker() -> None:
                while time.perf_counter() < deadline:
                    await one()

            await asyncio.gather(*(worker() for _ in range(max(1, args.concurrency))))
        else:
            await asyncio.gather(*(one(i) for i in range(args.requests)))
    duration = time.perf_counter() - started
    summary = summarize_latencies(latencies)
    return {
        "base_url": args.base_url,
        "requests": len(latencies),
        "requested": args.requests,
        "duration_seconds_target": float(getattr(args, "duration_seconds", 0.0) or 0.0),
        "concurrency": args.concurrency,
        "duration_seconds": round(duration, 2),
        "throughput_rps": round(len(latencies) / duration, 1) if duration > 0 else 0.0,
        "status_counts": {str(k): v for k, v in sorted(statuses.items())},
        "errors": errors[:10],
        **summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="WingWatch lightweight load probe")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--requests", type=int, default=300)
    parser.add_argument("--concurrency", type=int, default=12)
    parser.add_argument(
        "--duration-seconds",
        type=float,
        default=0.0,
        help="可选：按持续时间持续压测（>0 时忽略 --requests，用于短时长稳定性观察）",
    )
    parser.add_argument(
        "--admin-token",
        default=os.environ.get("WINGWATCH_ADMIN_TOKEN", "wingwatch-admin"),
    )
    parser.add_argument("--output", default="", help="可选：把压测结果 JSON 写入文件")
    args = parser.parse_args(argv)
    result = asyncio.run(_run(args))
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        from pathlib import Path

        Path(args.output).write_text(rendered, encoding="utf-8")
    print(rendered)
    ok = not result["errors"] and all(int(code) < 500 for code in result["status_counts"])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
