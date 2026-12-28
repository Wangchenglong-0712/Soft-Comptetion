"""平台加固与工程化：单 worker 约束、强制 HTTPS、管理员 TOTP/会话令牌、AI 配额与评测、
FlyAI 容错解析/告警阈值、迁移回滚与备份演练、跨品类 Mock 演示。"""

from __future__ import annotations

import json
import subprocess
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text

from app.api.deps import token_is_admin
from app.config import Settings
from app.db import build_engine, init_db
from app.diagnostics import (
    collect_config_warnings,
    detect_worker_count,
    enforce_single_worker,
)
from app.main import create_app
from app.migrations import LATEST_VERSION, current_schema_version, rollback_migrations, run_migrations
from app.services.admin_auth import (
    create_admin_session_token,
    generate_totp_secret,
    totp_code,
    verify_admin_session_token,
    verify_totp,
)
from app.services.ai_eval import evaluate_runtime
from app.services.client_ip import request_is_https
from app.services.real_flight import FlyAISource


# ---------- 单 worker 约束与配置告警 ----------


def test_detect_worker_count_and_single_worker_guard():
    assert detect_worker_count([], {}) == 1
    assert detect_worker_count(["--workers", "4"], {}) == 4
    assert detect_worker_count(["--workers=3"], {}) == 3
    assert detect_worker_count([], {"WEB_CONCURRENCY": "2"}) == 2
    settings = Settings(database_url="sqlite://")
    assert enforce_single_worker(settings, argv=["--workers", "1"], environ={}) == 1
    with pytest.raises(RuntimeError, match="禁止多 worker"):
        enforce_single_worker(settings, argv=["--workers", "2"], environ={})
    allowed = Settings(database_url="sqlite://", allow_multi_worker=True)
    assert enforce_single_worker(allowed, argv=["--workers", "2"], environ={}) == 2
    warnings = collect_config_warnings(settings)
    assert any("未强制 HTTPS" in item for item in warnings)


def test_multi_worker_startup_is_rejected(runtime, monkeypatch):
    monkeypatch.setattr("sys.argv", ["uvicorn", "app.main:app", "--workers", "2"])
    app = create_app(runtime=runtime)
    with pytest.raises(RuntimeError, match="禁止多 worker"):
        with TestClient(app):
            pass


# ---------- 强制 HTTPS（含可信代理） ----------


def test_request_is_https_trusted_proxy_only():
    assert request_is_https("https", "1.2.3.4", None, "") is True
    assert request_is_https("wss", "1.2.3.4", None, "") is True
    assert request_is_https("ws", "10.0.0.5", "https", "10.0.0.0/8") is True
    assert request_is_https("ws", "10.0.0.5", "http", "10.0.0.0/8") is False
    assert request_is_https("http", "1.2.3.4", "https", "") is False
    assert request_is_https("http", "10.0.0.5", "https", "10.0.0.0/8") is True
    assert request_is_https("http", "10.0.0.5", "http", "10.0.0.0/8") is False


def test_require_https_middleware_rejects_plain_http(runtime):
    runtime.settings.require_https = True
    app = create_app(runtime=runtime)
    with TestClient(app, base_url="http://testserver") as http_client:
        resp = http_client.get("/health")
        assert resp.status_code == 403
        assert "HTTPS" in resp.json()["detail"]
    with TestClient(app, base_url="https://testserver") as https_client:
        assert https_client.get("/health").status_code == 200


# ---------- 管理员 TOTP / 会话令牌 / 全局失败限流 ----------


def test_totp_generation_and_verification_window():
    secret = generate_totp_secret()
    assert len(secret) >= 32
    now = 1_700_000_000.0
    code = totp_code(secret, for_time=now)
    assert len(code) == 6 and code.isdigit()
    assert verify_totp(secret, code, for_time=now) is True
    assert verify_totp(secret, code, window=1, for_time=now + 30) is True
    assert verify_totp(secret, code, window=0, for_time=now + 90) is False
    assert verify_totp(secret, "000000", for_time=now) in (True, False)
    assert verify_totp(secret, "", for_time=now) is False
    assert verify_totp("!!!", code, for_time=now) is False


def test_admin_session_token_and_totp_login_flow(session_factory):
    secret = generate_totp_secret()
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        admin_token="strong-admin-token",
        admin_totp_secret=secret,
    )
    from app.runtime import build_runtime

    runtime = build_runtime(session_factory, settings=settings)
    app = create_app(runtime=runtime)
    with TestClient(app, base_url="https://testserver") as client:
        # 仅口令（缺少动态码）→ 401
        no_totp = client.post("/api/admin/session", json={"token": "strong-admin-token"})
        assert no_totp.status_code == 401
        assert "动态口令" in no_totp.json()["detail"]
        # 口令 + 动态码 → 12 小时会话令牌
        code = totp_code(secret)
        ok = client.post(
            "/api/admin/session", json={"token": "strong-admin-token", "totp": code}
        )
        assert ok.status_code == 200, ok.text
        session_token = ok.json()["admin_session_token"]
        assert ok.json()["totp_required"] is True
        assert ok.json()["expires_in_seconds"] == 12 * 3600
        # 会话令牌可访问管理员接口，无需每次带动态码
        assert client.get("/api/orders", headers={"X-Admin-Token": session_token}).status_code == 200
        # 原始管理员口令不带动态码仍被拒绝
        assert client.get("/api/orders", headers={"X-Admin-Token": "strong-admin-token"}).status_code == 401
        # 直接口令 + 已消费过的同一动态码 → 401（防重放）
        assert (
            client.get(
                "/api/orders",
                headers={"X-Admin-Token": "strong-admin-token", "X-Admin-TOTP": code},
            ).status_code
            == 401
        )
        # 下一个时间步的新动态码仍在 ±1 窗口内，可直连一次
        assert (
            client.get(
                "/api/orders",
                headers={
                    "X-Admin-Token": "strong-admin-token",
                    "X-Admin-TOTP": totp_code(secret, for_time=time.time() + 30),
                },
            ).status_code
            == 200
        )
    # token_is_admin 直接校验与过期
    assert verify_admin_session_token(settings, session_token) is True
    assert verify_admin_session_token(settings, session_token, now=time.time() + 13 * 3600) is False
    assert token_is_admin(runtime, session_token) is True
    # 修改管理员口令后旧会话令牌失效
    changed = settings.model_copy(update={"admin_token": "another-strong-token"})
    assert verify_admin_session_token(changed, session_token) is False


def test_admin_global_failure_lockout(user_client, runtime, monkeypatch):
    monkeypatch.setattr(runtime.settings, "admin_auth_failure_limit_per_minute", 2)
    for _ in range(2):
        resp = user_client.post(
            "/api/admin/session", json={"token": "wrong-admin-token"}
        )
        assert resp.status_code == 401
    blocked = user_client.post("/api/admin/session", json={"token": "wrong-admin-token"})
    assert blocked.status_code == 429
    # 正确口令也不受失败桶影响（login 成功后颁发会话）
    ok = user_client.post(
        "/api/admin/session", json={"token": runtime.settings.admin_token}
    )
    assert ok.status_code == 200


def test_invalid_totp_secret_rejected_at_settings_validation():
    with pytest.raises(ValueError, match="Base32"):
        Settings(database_url="sqlite://", admin_totp_secret="not-base32!!")


def test_recovery_code_rotation_revokes_device_tokens(user_client):
    reg = user_client.post("/api/users/register").json()
    old_headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    code = user_client.post("/api/users/transfer/code", headers=old_headers).json()[
        "transfer_code"
    ]
    claimed = user_client.post("/api/users/transfer/claim", json={"code": code["code"]}).json()
    device_headers = {
        "X-User-Id": claimed["user_id"],
        "X-User-Secret": claimed["user_secret"],
    }
    assert user_client.get("/api/users/me", headers=device_headers).status_code == 200
    rotated = user_client.post("/api/me/recovery-code/rotate", headers=old_headers)
    assert rotated.status_code == 200
    new_secret = rotated.json()["user_secret"]
    assert rotated.json()["device_tokens_revoked"] is True
    # 旧恢复码与已迁移设备令牌都失效
    assert user_client.get("/api/users/me", headers=old_headers).status_code == 401
    assert user_client.get("/api/users/me", headers=device_headers).status_code == 401
    new_headers = {"X-User-Id": reg["user_id"], "X-User-Secret": new_secret}
    assert user_client.get("/api/users/me", headers=new_headers).status_code == 200


# ---------- FlyAI 容错解析 / 解析失败告警阈值 ----------


def test_flyai_tolerates_log_prefix_and_alerts_on_parse_failure_threshold(monkeypatch):
    sample = {
        "data": {
            "itemList": [
                {
                    "ticketPrice": 500,
                    "journeys": [
                        {
                            "journeyType": "直达",
                            "totalDuration": 120,
                            "segments": [
                                {
                                    "marketingTransportNo": "MU5108",
                                    "marketingTransportName": "东航",
                                    "depCityName": "福州",
                                    "arrCityName": "成都",
                                    "depDateTime": "2027-02-14 19:30:00",
                                    "arrDateTime": "2027-02-14 22:00:00",
                                    "quantity": 3,
                                    "seatClassName": "经济舱",
                                }
                            ],
                        }
                    ],
                }
            ]
        }
    }
    outputs = [
        "warming up...\n" + json.dumps(sample, ensure_ascii=False) + "\nbye",
        "not-json",
        "also-not-json",
        "third-bad",
    ]

    def fake_run(*args, **kwargs):
        text_out = outputs.pop(0)
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=text_out, stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    alerts: list[tuple[int, str]] = []
    source = FlyAISource(
        "flyai",
        retries=0,
        parse_failure_alert_threshold=3,
        on_parse_failure=lambda count, reason: alerts.append((count, reason)),
    )
    flights = source.search_flights("福州", "成都", "2027-02-14")
    assert flights and flights[0]["flight_no"] == "MU5108"
    assert flights[0]["price"] == 700
    assert source.consecutive_parse_failures == 0
    assert source.search_flights("福州", "成都", "2027-02-14") is None
    assert source.search_flights("福州", "成都", "2027-02-14") is None
    assert alerts == []
    assert source.search_flights("福州", "成都", "2027-02-14") is None
    assert len(alerts) == 1 and alerts[0][0] == 3 and alerts[0][1] == "invalid_json"
    assert source.parse_failures == 3
    assert source.last_parse_failure_reason == "invalid_json"


def test_flyai_structure_anomalies_and_metrics_aggregation():
    source = FlyAISource("flyai", retries=0)
    source._record_parse_failure("non_object_json")  # noqa: SLF001
    source._record_parse_failure("data_not_object")  # noqa: SLF001

    class L1:
        parse_failures = 2

    class L2:
        parse_failures = 3

    class Failover:
        sources = [L1(), L2()]

    from app.api.health import _collect_parse_failures

    assert _collect_parse_failures(source) == 2
    assert _collect_parse_failures(Failover()) == 5
    assert _collect_parse_failures(None) == 0


# ---------- AI 成本护栏 / 评测集 / 统计 ----------


def test_ai_quota_blocks_cloud_calls_and_local_calls_do_not_count(user_client, runtime, monkeypatch):
    monkeypatch.setattr(runtime.settings, "ai_daily_cloud_call_limit", 1)
    reg = user_client.post("/api/users/register").json()
    headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
    # 本地调用不占云端配额
    runtime.ai_audit.record(
        purpose="draft", provider="rules", model="rules", mode="local", user_id=reg["user_id"]
    )
    assert runtime.ai_audit.count_cloud_today(reg["user_id"]) == 0
    runtime.ai_audit.record(
        purpose="agent_run",
        provider="deepseek",
        model="deepseek-chat",
        mode="cloud",
        user_id=reg["user_id"],
        checks_passed=False,
    )
    assert runtime.ai_audit.count_cloud_today(reg["user_id"]) == 1
    res = user_client.post(
        "/api/ai/draft",
        json={"text": "帮我蹲明天福州飞成都的机票，预算800"},
        headers=headers,
    )
    assert res.status_code == 429
    assert "今日云端 AI 调用已达上限" in res.json()["detail"]
    stats = runtime.ai_audit.stats(user_id=reg["user_id"])
    assert stats["total"] == 2
    assert stats["fallbacks"] == {}
    assert "adoption_rate" in stats


def test_ai_quota_guard_reserves_atomically_and_releases(runtime, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    from app.services.ai_quota import AIQuotaExceeded, AIQuotaGuard

    monkeypatch.setattr(runtime.settings, "ai_daily_cloud_call_limit", 2)
    guard = AIQuotaGuard(runtime.ai_audit, runtime.settings)
    successes: list[str] = []
    failures = 0

    def _try_reserve() -> str | None:
        try:
            return guard.reserve("u_atomic")
        except AIQuotaExceeded:
            return None

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: _try_reserve(), range(8)))
    successes = [token for token in results if token]
    failures = sum(1 for token in results if token is None)
    assert len(successes) == 2 and failures == 6
    assert guard.pending_count("u_atomic") == 2
    assert guard.has_capacity("u_atomic") is False
    guard.release(successes[0])
    assert guard.pending_count("u_atomic") == 1
    assert guard.has_capacity("u_atomic") is True
    # 已释放名额可被下一次原子预留使用
    assert guard.reserve("u_atomic") is not None
    assert guard.has_capacity("u_atomic") is False


def test_ai_offline_eval_set_passes_on_local_runtime(runtime):
    result = evaluate_runtime(runtime)
    assert result["total"] >= 55
    assert result["accuracy"] >= 0.9
    assert result["suites"]["intent"]["accuracy"] == 1.0
    assert result["suites"]["guardrail"]["accuracy"] == 1.0
    assert result["suites"]["agent"]["accuracy"] == 1.0
    # v3：开发集 + 独立留出集 + 红队集分别统计，留出/红队全过才代表可泛化
    assert result["splits"]["development"]["total"] == 31
    assert result["splits"]["development"]["accuracy"] == 1.0
    assert result["splits"]["heldout"]["total"] >= 15
    assert result["splits"]["heldout"]["accuracy"] == 1.0
    assert result["splits"]["redteam"]["total"] >= 15
    assert result["splits"]["redteam"]["accuracy"] == 1.0


# ---------- 迁移回滚 / 备份恢复演练 ----------


def test_migration_rollback_roundtrip(tmp_path):
    engine = build_engine(f"sqlite:///{(tmp_path / 'rollback.db').as_posix()}")
    try:
        init_db(engine)
        assert current_schema_version(engine) == LATEST_VERSION
        rolled = rollback_migrations(engine, "0014_user_ai_settings")
        assert rolled == [
            "0025_ai_watch_director",
            "0024_ai_token_usage",
            "0023_admin_sessions",
            "0022_order_scheduler_states",
            "0021_notification_channel_events",
            "0020_admin_action_logs",
            "0019_calendar_subscriptions",
            "0018_order_poll_diagnostics",
            "0017_daily_briefs",
            "0016_web_push_subscriptions",
            "0015_offer_duration_columns",
        ]
        inspector = inspect(engine)
        assert "daily_briefs" not in inspector.get_table_names()
        assert "ai_watch_logs" not in inspector.get_table_names()
        assert "ai_strategy_proposals" not in inspector.get_table_names()
        assert "ai_auto_actions" not in inspector.get_table_names()
        assert "ai_autonomy" not in {
            c["name"] for c in inspector.get_columns("delegation_orders")
        }
        assert "admin_sessions" not in inspector.get_table_names()
        assert "admin_totp_counters" not in inspector.get_table_names()
        assert "order_scheduler_states" not in inspector.get_table_names()
        assert "notification_channel_events" not in inspector.get_table_names()
        assert "admin_action_logs" not in inspector.get_table_names()
        assert "calendar_subscriptions" not in inspector.get_table_names()
        assert "web_push_subscriptions" not in inspector.get_table_names()
        assert "order_poll_diagnostics" not in inspector.get_table_names()
        assert current_schema_version(engine) == "0014_user_ai_settings"
        assert "arr_time" not in {c["name"] for c in inspector.get_columns("flight_offer_snapshots")}
        assert "total_tokens" not in {
            c["name"] for c in inspect(engine).get_columns("ai_invocations")
        }

        rolled2 = rollback_migrations(engine, "0001_baseline")
        assert "0014_user_ai_settings" in rolled2 and "0002_fare_breakdown_and_price_basis" in rolled2
        assert current_schema_version(engine) == "0001_baseline"
        names = set(inspect(engine).get_table_names())
        assert "user_ai_settings" not in names and "agent_sessions" not in names
        assert "fare_source" not in {
            c["name"] for c in inspect(engine).get_columns("decision_cards")
        }

        reapplied = run_migrations(engine)
        assert current_schema_version(engine) == LATEST_VERSION
        assert "0016_web_push_subscriptions" in reapplied
        with engine.connect() as conn:
            assert conn.execute(text("SELECT COUNT(*) FROM schema_migrations")).scalar_one() == len(
                reapplied
            ) + 1
    finally:
        engine.dispose()


def test_backup_restore_drill_script(tmp_path):
    from scripts.backup_drill import run_backup_restore_drill

    result = run_backup_restore_drill()
    assert result["ok"] is True
    assert "verify_rows_and_integrity_ok" in result["steps"]


# ---------- 跨品类 Mock 演示（统一委托引擎） ----------


def test_multicategory_demo_seed_and_injection(client):
    seeded = client.post("/api/demo/seed-multicategory").json()
    assert seeded["status"] == "seeded"
    assert len(seeded["orders"]) == 5
    assert seeded["categories"].count("flight") == 3
    assert "ticket" in seeded["categories"] and "restaurant" in seeded["categories"]
    orders = client.get("/api/orders").json()["orders"]
    assert {o["category"] for o in orders} == {"flight", "ticket", "restaurant"}

    event = client.post("/api/demo/inject/refund_exhibition").json()["event"]
    assert event["source"] == "ticket"
    cards = client.get("/api/cards").json()["cards"]
    assert any("梵高" in str(card.get("order_target") or "") for card in cards)

    vacancy = client.post("/api/demo/inject/hotpot_vacancy").json()["event"]
    assert vacancy["source"] == "restaurant"
    cards = client.get("/api/cards").json()["cards"]
    assert any("海底捞" in str(card.get("order_target") or "") or "海底捞" in str(card.get("title") or "") for card in cards)


def test_sandbox_session_can_seed_mock_categories(user_client):
    session = user_client.post("/api/sandbox/session?mock_categories=true").json()
    assert session["mock_categories"] is True
    assert len(session["orders"]) == 5
