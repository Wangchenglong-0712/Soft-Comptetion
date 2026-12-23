"""Python 依赖漏洞扫描脚本测试（MockTransport 零网络）。"""

from __future__ import annotations

import httpx

from scripts.audit_python_deps import (
    OSV_QUERY_URL,
    audit_requirements_text,
    main,
    parse_requirements,
)


def test_parse_requirements_reads_lock_pins():
    text = """
# comment
annotated-doc==0.0.7
fastapi==0.168.3  # inline
-r other.txt
httpx>=0.1
FastAPI==0.168.3
"""
    assert parse_requirements(text) == [
        ("annotated-doc", "0.0.7"),
        ("fastapi", "0.168.3"),
    ]


def test_parse_requirements_and_audit_with_mock_osv():
    packages = parse_requirements("fastapi==0.1.0\nhttpx==0.2.0\nfastapi==0.1.0\n")
    assert packages == [("fastapi", "0.1.0"), ("httpx", "0.2.0")]

    requests_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests_seen.append(str(request.url))
        if str(request.url) == OSV_QUERY_URL:
            assert request.method == "POST"
            return httpx.Response(
                200,
                json={
                    "results": [
                        {"vulns": [{"id": "GHSA-test-0001"}]},
                        {},
                    ]
                },
            )
        if str(request.url).endswith("/v1/vulns/GHSA-test-0001"):
            return httpx.Response(
                200,
                json={
                    "id": "GHSA-test-0001",
                    "aliases": ["CVE-2026-0001"],
                    "summary": "demo vulnerability",
                    "severity": [{"type": "CVSS_V3", "score": "CVSS:3.1/AV:N"}],
                },
            )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    report = audit_requirements_text("fastapi==0.1.0\nhttpx==0.2.0\n", client=client)
    assert report["checked"] == 2
    assert report["vulnerable_packages"] == 1
    vuln = report["vulnerabilities"][0]
    assert vuln["package"] == "fastapi" and vuln["id"] == "GHSA-test-0001"
    assert vuln["summary"] == "demo vulnerability" and vuln["aliases"] == ["CVE-2026-0001"]
    assert sum(1 for url in requests_seen if "querybatch" in url) == 1
    assert sum(1 for url in requests_seen if "vulns/GHSA" in url) == 1

    clean_client = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(200, json={"results": [{}, {}]})
        )
    )
    clean = audit_requirements_text("fastapi==0.1.0\nhttpx==0.2.0\n", client=clean_client)
    assert clean["vulnerabilities"] == [] and clean["vulnerable_packages"] == 0


def test_cli_reports_missing_input(tmp_path):
    assert main(["--input", str(tmp_path / "missing.lock")]) == 2
