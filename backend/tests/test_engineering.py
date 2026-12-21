"""工程化能力测试：迁移、就绪探针、请求 ID/错误信封、结构化日志与配置校验。"""

from __future__ import annotations

import json
import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app import __version__
from app.config import Settings
from app.db import init_db
from app.main import create_app
from app.migrations import (
    BASELINE_VERSION,
    LATEST_VERSION,
    MIGRATIONS,
    Migration,
    applied_versions,
    current_schema_version,
    pending_versions,
    run_migrations,
)
from app.observability import JsonLogFormatter, resolve_request_id
from app.runtime import build_runtime


# ---------- 版本化迁移 ----------


def test_init_db_applies_baseline_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'eng.db'}")
    try:
        init_db(engine)
        assert applied_versions(engine) == [BASELINE_VERSION]
        assert current_schema_version(engine) == LATEST_VERSION
        assert pending_versions(engine) == []
        # 重复 init_db 不重复记录版本
        init_db(engine)
        assert applied_versions(engine) == [BASELINE_VERSION]
        assert run_migrations(engine) == []
        # 迁移记录表字段完整
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT version, name, applied_at FROM schema_migrations")
            ).one()
        assert row[0] == BASELINE_VERSION and row[1] and row[2]
    finally:
        engine.dispose()


def test_custom_migration_applies_once_and_failed_migration_not_recorded(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'eng_custom.db'}")
    try:
        init_db(engine)

        def good(conn) -> None:
            conn.execute(text("CREATE TABLE eng_demo (id INTEGER PRIMARY KEY, note TEXT)"))

        def bad(conn) -> None:
            raise RuntimeError("migration boom")

        migrations = (
            *MIGRATIONS,
            Migration("0002_good", "create eng_demo", good),
            Migration("0003_bad", "always fail", bad),
        )
        with pytest.raises(RuntimeError, match="migration boom"):
            run_migrations(engine, migrations=migrations)
        # 本批次迁移在同一事务内：任一项失败则整批回滚（版本记录不落库）
        assert applied_versions(engine) == [BASELINE_VERSION]
        assert pending_versions(engine, migrations=migrations) == ["0002_good", "0003_bad"]
        assert not inspect(engine).has_table("eng_demo")

        # 修复坏迁移后重新执行全部待执行项；已执行的 baseline 不会重复执行
        executed: list[str] = []

        def fixed(conn) -> None:
            executed.append("fixed")
            conn.execute(text("CREATE TABLE eng_fixed (id INTEGER PRIMARY KEY)"))

        repaired = (
            *MIGRATIONS,
            Migration("0002_good", "create eng_demo", good),
            Migration("0003_bad", "fixed", fixed),
        )
        newly = run_migrations(engine, migrations=repaired)
        assert newly == ["0002_good", "0003_bad"]
        assert executed == ["fixed"]
        assert applied_versions(engine) == [BASELINE_VERSION, "0002_good", "0003_bad"]
        assert inspect(engine).has_table("eng_demo") and inspect(engine).has_table("eng_fixed")
    finally:
        engine.dispose()


def test_migrate_cli_upgrade_check_status(tmp_path, monkeypatch, capsys):
    from app import migrate

    settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'cli.db'}",
        background_sweeper_enabled=False,
        real_flight_enabled=False,
    )
    monkeypatch.setattr(migrate, "get_settings", lambda: settings)

    assert migrate.main(["upgrade"]) == 0
    upgraded = json.loads(capsys.readouterr().out)
    assert upgraded["up_to_date"] is True
    assert upgraded["current_version"] == LATEST_VERSION
    assert upgraded["pending"] == []

    assert migrate.main(["check"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["up_to_date"] is True

    # 全新空库：check 返回 1 且列出待执行基线
    empty_settings = Settings(
        _env_file=None,
        database_url=f"sqlite:///{tmp_path / 'empty.db'}",
        background_sweeper_enabled=False,
        real_flight_enabled=False,
    )
    monkeypatch.setattr(migrate, "get_settings", lambda: empty_settings)
    assert migrate.main(["check"]) == 1
    empty = json.loads(capsys.readouterr().out)
    assert empty["current_version"] is None
    assert empty["pending"] == [BASELINE_VERSION]


# ---------- 就绪/存活探针与配置告警 ----------


def test_ready_reports_db_schema_version_and_warnings(client):
    resp = client.get("/ready")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "ready"
    assert body["service"] == "wingwatch"
    assert body["version"] == __version__
    assert body["schema_version"] == LATEST_VERSION
    assert body["latest_schema_version"] == LATEST_VERSION
    assert body["pending_migrations"] == []
    assert body["checks"] == {"database": "ok", "schema": "ok"}
    assert isinstance(body["warnings"], list)
    assert "X-Request-ID" in resp.headers


def test_ready_returns_503_when_schema_not_initialized():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        background_sweeper_enabled=False,
        real_flight_enabled=False,
    )
    runtime = build_runtime(sessionmaker(bind=engine, expire_on_commit=False), settings=settings)
    try:
        with TestClient(create_app(runtime=runtime)) as bare:
            resp = bare.get("/ready")
            assert resp.status_code == 503
            body = resp.json()
            assert body["status"] == "not_ready"
            assert body["checks"]["database"] == "ok"  # SELECT 1 可用
            assert body["checks"]["schema"] == "missing"
            assert body["pending_migrations"] == [BASELINE_VERSION]
            # 存活探针不依赖数据库表结构，仍返回原契约
            assert bare.get("/health").json() == {"status": "ok", "service": "wingwatch"}
    finally:
        engine.dispose()


def test_config_rejects_invalid_bounds_and_normalizes_log_level():
    assert Settings(_env_file=None, log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError):
        Settings(_env_file=None, real_flight_interval_seconds=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, source_health_failure_rate_threshold=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, source_health_failure_threshold=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, quiet_hours_start=23)  # 只配开始、未配结束
    with pytest.raises(ValidationError):
        Settings(_env_file=None, quiet_hours_end=7)
    with pytest.raises(ValidationError):
        Settings(
            _env_file=None,
            source_health_window_size=3,
            source_health_window_min_samples=4,
        )
    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="verbose")
    # 合法免打扰时段（支持跨夜）可加载
    assert Settings(_env_file=None, quiet_hours_start=23, quiet_hours_end=7).quiet_hours_end == 7


# ---------- 请求 ID / 统一错误信封 / 结构化日志 ----------


def test_request_id_echo_generate_and_sanitize(client):
    ok = client.get("/health", headers={"X-Request-ID": "trace-abc.123"})
    assert ok.status_code == 200
    assert ok.headers["X-Request-ID"] == "trace-abc.123"
    assert ok.json() == {"status": "ok", "service": "wingwatch"}

    generated = client.get("/health")
    rid = generated.headers["X-Request-ID"]
    assert len(rid) == 12 and all(ch in "0123456789abcdef" for ch in rid)

    # 非法/过长/含注入字符的请求 ID 不被透传，重新生成
    dirty = client.get("/health", headers={"X-Request-ID": "bad id; drop\r\n"})
    assert dirty.headers["X-Request-ID"] != "bad id; drop"
    assert resolve_request_id("x" * 65) != "x" * 65
    assert resolve_request_id("") != ""


def test_error_envelope_preserves_detail_and_adds_request_id(client):
    rid = "err-trace-001"
    headers = {"X-Request-ID": rid}

    not_found = client.get("/api/orders/99999", headers=headers)
    assert not_found.status_code == 404
    body = not_found.json()
    assert "委托单不存在" in body["detail"]
    assert body["error"] == "http_error"
    assert body["request_id"] == rid
    assert not_found.headers["X-Request-ID"] == rid

    validation = client.post("/api/orders/parse", json={}, headers=headers)
    assert validation.status_code == 422
    body = validation.json()
    assert isinstance(body["detail"], list) and body["detail"]
    assert body["error"] == "validation_error"
    assert body["request_id"] == rid

    # 401 同样使用统一错误信封
    unauth = client.get(
        "/api/orders", headers={"X-Request-ID": rid, "X-Admin-Token": "wrong"}
    )
    assert unauth.status_code == 401
    assert unauth.json()["error"] == "http_error"
    assert unauth.json()["request_id"] == rid


def test_access_log_carries_request_id_and_no_secret_or_query(caplog):
    caplog.set_level(logging.INFO)
    settings = Settings(
        _env_file=None,
        database_url="sqlite://",
        real_flight_enabled=False,
        background_sweeper_enabled=False,
    )
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    init_db(engine)
    runtime = build_runtime(sessionmaker(bind=engine, expire_on_commit=False), settings=settings)
    try:
        with TestClient(create_app(runtime=runtime)) as client:
            rid = "log-trace-42"
            resp = client.get(
                "/api/orders?user_id=u_demo&secret_query=SHOULD_NOT_LOG",
                headers={
                    "X-Request-ID": rid,
                    "X-Admin-Token": settings.admin_token,
                },
            )
            assert resp.status_code == 200
        access_records = [r for r in caplog.records if r.name == "wingwatch.access"]
        matched = [r for r in access_records if getattr(r, "request_id", None) == rid]
        assert matched, "应记录带 request_id 的访问日志"
        record = matched[-1]
        assert getattr(record, "method", None) == "GET"
        assert getattr(record, "path", None) == "/api/orders"
        assert getattr(record, "status", None) == 200
        assert isinstance(getattr(record, "duration_ms", None), float)
        rendered = record.getMessage()
        assert "secret_query" not in rendered
        assert "SHOULD_NOT_LOG" not in rendered
        assert settings.admin_token not in rendered
    finally:
        engine.dispose()


def test_json_log_formatter_outputs_structured_fields():
    formatter = JsonLogFormatter()
    record = logging.LogRecord(
        name="wingwatch.access",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="GET /api/orders -> 200 (1.5ms)",
        args=(),
        exc_info=None,
    )
    record.request_id = "rid-1"
    record.method = "GET"
    record.path = "/api/orders"
    record.status = 200
    record.duration_ms = 1.5
    payload = json.loads(formatter.format(record))
    assert payload["level"] == "INFO"
    assert payload["logger"] == "wingwatch.access"
    assert payload["message"] == "GET /api/orders -> 200 (1.5ms)"
    assert payload["request_id"] == "rid-1"
    assert payload["status"] == 200
    assert payload["duration_ms"] == 1.5
    assert "ts" in payload
