"""真实数据源脱敏样例回归：FlyAI 响应与官方下单页解析固定 fixtures（零网络）。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from app.services.fare_probe_agent import extract_checkout_observation
from app.services.real_flight import FlyAISource
from scripts.live_probe import summarize_flights

FIXTURES = Path(__file__).parent / "fixtures"


def test_flyai_sanitized_sample_fixture_parses_expected_fields():
    data = json.loads((FIXTURES / "flyai_sample.json").read_text(encoding="utf-8"))
    items = data["data"]["itemList"]
    parsed = [FlyAISource._parse_item(item, "2027-02-14") for item in items]
    assert all(item is not None for item in parsed)

    direct, transfer = parsed
    assert direct["flight_no"] == "ZH9494"
    assert direct["ticket_price"] == 960
    assert direct["airport_fee"] == 50
    assert direct["fuel_surcharge"] == 150
    assert direct["price"] == 1160
    assert direct["journey_type"] == "直达"
    assert direct["booking_url"].startswith("https://router.feizhu.com")
    # 中转逐段累计费用且保留全部航段
    assert transfer["flight_no"] == "BK3014"
    assert len(transfer["segments"]) == 2
    assert transfer["stops"] == 1
    assert transfer["ticket_price"] == 576
    assert transfer["price"] > transfer["ticket_price"]


def test_flyai_fixture_parser_skips_dirty_items():
    data = json.loads((FIXTURES / "flyai_sample.json").read_text(encoding="utf-8"))
    polluted = {"data": {"itemList": [{"journeys": []}, {"ticketPrice": "0"}, *data["data"]["itemList"]]}}
    items = polluted["data"]["itemList"]
    parsed = [FlyAISource._parse_item(item, "2027-02-14") for item in items]
    assert parsed[0] is None
    assert parsed[1] is None
    assert sum(1 for item in parsed if item) == 2


def test_checkout_page_fixtures_extract_verified_and_login_wall():
    real_html = (FIXTURES / "checkout_real_page.html").read_text(encoding="utf-8")
    obs = extract_checkout_observation(real_html)
    assert obs["verified"] is True
    assert obs["total"] == 970
    assert obs["airport_fee"] == 50
    assert obs["fuel_surcharge"] == 120

    wall_html = (FIXTURES / "checkout_login_wall.html").read_text(encoding="utf-8")
    wall = extract_checkout_observation(wall_html)
    assert wall["verified"] is False
    assert wall["login_required"] is True


def test_flyai_parse_failure_counter_and_live_probe_summary(monkeypatch):
    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout="not-json", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    source = FlyAISource("flyai", retries=0)
    assert source.search_flights("福州", "成都", "2027-02-14") is None
    assert source.parse_failures == 1
    assert summarize_flights(None, parse_failures=source.parse_failures) == {
        "ok": False,
        "returned": 0,
        "min_price": None,
        "parse_failures": 1,
    }
    summary = summarize_flights([{"price": 900}, {"price": 750}])
    assert summary["ok"] is True and summary["min_price"] == 750 and summary["returned"] == 2

    # 上游 CLI 在 JSON 前输出日志/提示：容错解析仍可恢复航班列表
    wrapped = (FIXTURES / "flyai_wrapped_log.txt").read_text(encoding="utf-8")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(
            args=args[0], returncode=0, stdout=wrapped, stderr=""
        ),
    )
    tolerant = FlyAISource("flyai", retries=0)
    flights = tolerant.search_flights("福州", "成都", "2027-02-14")
    assert flights and flights[0]["flight_no"] == "ZH9001"
    assert flights[0]["price"] == 700
    assert flights[0]["baggage_kg"] == 20
    assert flights[0]["refundable"] is True
    assert tolerant.parse_failures == 0
