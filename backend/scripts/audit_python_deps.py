"""Python 依赖漏洞扫描（零新增依赖，查询 OSV.dev 公开 API）。

用法（backend/ 目录）：
    python -X utf8 scripts/audit_python_deps.py
    python -X utf8 scripts/audit_python_deps.py --input requirements.lock --output data/audit.json

退出码：0 无已知漏洞；1 发现漏洞；2 网络/解析失败（CI 会失败并提示重试）。
只读取 requirements.lock 的 `name==version`，不安装任何工具、不修改环境。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import httpx

OSV_QUERY_URL = "https://api.osv.dev/v1/querybatch"
OSV_VULN_URL = "https://api.osv.dev/v1/vulns/{vuln_id}"
_REQUIREMENT_RE = re.compile(r"^\s*([A-Za-z0-9_.\-]+)\s*==\s*([^\s;#]+)")


def parse_requirements(text: str) -> list[tuple[str, str]]:
    packages: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for raw in str(text or "").splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        match = _REQUIREMENT_RE.match(line)
        if not match:
            continue
        name, version = match.group(1), match.group(2)
        key = (name.lower(), version)
        if key in seen:
            continue
        seen.add(key)
        packages.append((name, version))
    return packages


def _query_osv(
    packages: list[tuple[str, str]], client: httpx.Client
) -> dict[tuple[str, str], list[str]]:
    if not packages:
        return {}
    payload = {
        "queries": [
            {"package": {"ecosystem": "PyPI", "name": name}, "version": version}
            for name, version in packages
        ]
    }
    response = client.post(OSV_QUERY_URL, json=payload)
    response.raise_for_status()
    data = response.json()
    results = data.get("results") or []
    found: dict[tuple[str, str], list[str]] = {}
    for index, item in enumerate(results):
        if index >= len(packages):
            break
        ids = [str(v.get("id")) for v in (item.get("vulns") or []) if v.get("id")]
        if ids:
            found[packages[index]] = ids
    return found


def _fetch_summary(vuln_id: str, client: httpx.Client) -> dict:
    try:
        response = client.get(OSV_VULN_URL.format(vuln_id=vuln_id))
        if response.status_code != 200:
            return {"id": vuln_id}
        data = response.json()
        return {
            "id": vuln_id,
            "aliases": list(data.get("aliases") or []),
            "summary": str(data.get("summary") or "")[:240],
            "severity": [
                str(item.get("score") or item.get("type") or "")
                for item in (data.get("severity") or [])
            ][:2],
        }
    except (httpx.HTTPError, ValueError):
        return {"id": vuln_id}


def audit_requirements_text(
    text: str, *, client: httpx.Client
) -> dict:
    packages = parse_requirements(text)
    found = _query_osv(packages, client)
    details_cache: dict[str, dict] = {}
    vulnerabilities: list[dict] = []
    for (name, version), ids in sorted(found.items()):
        for vuln_id in ids:
            detail = details_cache.get(vuln_id)
            if detail is None:
                detail = _fetch_summary(vuln_id, client)
                details_cache[vuln_id] = detail
            vulnerabilities.append({"package": name, "version": version, **detail})
    return {
        "checked": len(packages),
        "vulnerable_packages": len(found),
        "vulnerabilities": vulnerabilities,
        "sources": ["https://osv.dev"],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Audit Python lockfile against OSV.dev")
    default_input = Path(__file__).resolve().parents[1] / "requirements.lock"
    parser.add_argument("--input", default=str(default_input))
    parser.add_argument("--output", default="")
    parser.add_argument("--timeout", type=float, default=20.0)
    args = parser.parse_args(argv)
    path = Path(args.input)
    if not path.exists():
        print(f"requirements file not found: {path}", file=sys.stderr)
        return 2
    try:
        text = path.read_text(encoding="utf-8-sig")
        with httpx.Client(timeout=args.timeout) as client:
            report = audit_requirements_text(text, client=client)
    except (httpx.HTTPError, ValueError, OSError) as exc:
        print(f"python dependency audit failed to query OSV: {exc}", file=sys.stderr)
        return 2
    if args.output:
        output_path = Path(args.output)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["vulnerabilities"]:
        print(
            f"found {len(report['vulnerabilities'])} known vulnerabilities",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
