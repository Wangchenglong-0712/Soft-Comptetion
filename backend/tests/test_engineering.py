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

# 全部迁移版本（按版本号升序）：0001_baseline + 0002_fare_breakdown_and_price_basis + ...
ALL_VERSIONS = [m.version for m in sorted(MIGRATIONS, key=lambda m: m.version)]
FARE_MIGRATION_VERSION = "0002_fare_breakdown_and_price_basis"


# ---------- 版本化迁移 ----------


def test_init_db_applies_baseline_and_is_idempotent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'eng.db'}")
    try:
        init_db(engine)
        assert applied_versions(engine) == ALL_VERSIONS
        assert applied_versions(engine)[0] == BASELINE_VERSION
        assert current_schema_version(engine) == LATEST_VERSION
        assert pending_versions(engine) == []
        # 重复 init_db 不重复记录版本
        init_db(engine)
        assert applied_versions(engine) == ALL_VERSIONS
        assert run_migrations(engine) == []
        # 迁移记录表字段完整
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT version, name, applied_at FROM schema_migrations WHERE version = :v"),
                {"v": BASELINE_VERSION},
            ).one()
            count = conn.execute(text("SELECT COUNT(*) FROM schema_migrations")).scalar_one()
        assert row[0] == BASELINE_VERSION and row[1] and row[2]
        assert count == len(ALL_VERSIONS)
    finally:
        engine.dispose()


def test_migration_0002_upgrades_legacy_schema_and_marks_old_snapshots(tmp_path):
    """0002：旧库补含税明细列与价格口径列；历史快照标记为 ticket；新库重复执行幂等。"""
    from app.models import DecisionCard, FlightOfferSnapshot, FlightPriceSnapshot

    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    try:
        # 模拟升级前的旧表结构（没有 ticket_price / airport_fee / fuel_surcharge / price_basis）
        with engine.begin() as conn:
            conn.execute(
                text(
                    "CREATE TABLE decision_cards (id INTEGER PRIMARY KEY, order_id INTEGER, "
                    "event_id INTEGER, title VARCHAR(256), price INTEGER, quantity INTEGER, "
                    "deadline_at DATETIME, alternatives JSON, comparisons JSON, reasons JSON, "
                    "source_note VARCHAR(128), weather VARCHAR(128), status VARCHAR(32), "
                    "created_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO decision_cards (id, order_id, event_id, title, price, quantity, "
                    "deadline_at, status, created_at) VALUES (1, 1, 1, '旧决策卡', 500, 1, "
                    "'2026-12-20 10:00:00', 'pending', '2026-12-20 09:45:00')"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE flight_price_snapshots (id INTEGER PRIMARY KEY, route VARCHAR(64), "
                    "date VARCHAR(16), min_price INTEGER, flight_no VARCHAR(16), checked_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO flight_price_snapshots (id, route, date, min_price, flight_no, "
                    "checked_at) VALUES (1, '福州-成都', '2027-02-14', 500, 'MU5108', "
                    "'2026-12-20 10:00:00')"
                )
            )
            conn.execute(
                text(
                    "CREATE TABLE flight_offer_snapshots (id INTEGER PRIMARY KEY, route VARCHAR(64), "
                    "date VARCHAR(16), flight_no VARCHAR(16), airline VARCHAR(64), "
                    "journey_type VARCHAR(16), depart_time VARCHAR(8), cabin_class VARCHAR(32), "
                    "seats INTEGER, price INTEGER, source VARCHAR(16), observed_at DATETIME)"
                )
            )
            conn.execute(
                text(
                    "INSERT INTO flight_offer_snapshots (id, route, date, flight_no, airline, "
                    "journey_type, depart_time, cabin_class, seats, price, source, observed_at) "
                    "VALUES (1, '福州-成都', '2027-02-14', 'MU5108', '东航', '直达', '20:10', "
                    "'经济舱', 3, 500, 'real', '2026-12-20 10:00:00')"
                )
            )

        init_db(engine)
        assert applied_versions(engine) == ALL_VERSIONS
        assert current_schema_version(engine) == LATEST_VERSION
        inspector = inspect(engine)
        card_cols = {c["name"] for c in inspector.get_columns("decision_cards")}
        assert {"ticket_price", "airport_fee", "fuel_surcharge"} <= card_cols
        for table in ("flight_price_snapshots", "flight_offer_snapshots"):
            assert "price_basis" in {c["name"] for c in inspector.get_columns(table)}

        # 旧数据：历史快照标为 ticket（票面价口径）；旧决策卡含税明细为空
        with sessionmaker(bind=engine, expire_on_commit=False)() as session:
            old_snap = session.get(FlightPriceSnapshot, 1)
            old_offer = session.get(FlightOfferSnapshot, 1)
            old_card = session.get(DecisionCard, 1)
            assert old_snap.price_basis == "ticket"
            assert old_offer.price_basis == "ticket"
            assert old_card.ticket_price is None and old_card.airport_fee is None
            # 新写入的行走模型默认值 final
            new_snap = FlightPriceSnapshot(
                route="福州-成都", date="2027-02-14", min_price=700, flight_no="MU5108"
            )
            session.add(new_snap)
            session.commit()
            assert new_snap.price_basis == "final"

        # 重复 init_db 幂等：不重复加列、不重复记版本
        init_db(engine)
        assert applied_versions(engine) == ALL_VERSIONS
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
            Migration("0007_good", "create eng_demo", good),
            Migration("0008_bad", "always fail", bad),
        )
        with pytest.raises(RuntimeError, match="migration boom"):
            run_migrations(engine, migrations=migrations)
        # 本批次迁移在同一事务内：任一项失败则整批回滚（版本记录不落库）
        assert applied_versions(engine) == ALL_VERSIONS
        assert pending_versions(engine, migrations=migrations) == [
            "0007_good",
            "0008_bad",
        ]
        assert not inspect(engine).has_table("eng_demo")

        # 修复坏迁移后重新执行全部待执行项；已执行的 baseline 不会重复执行
        executed: list[str] = []

        def fixed(conn) -> None:
            executed.append("fixed")
            conn.execute(text("CREATE TABLE eng_fixed (id INTEGER PRIMARY KEY)"))

        repaired = (
            *MIGRATIONS,
            Migration("0007_good", "create eng_demo", good),
            Migration("0008_bad", "fixed", fixed),
        )
        newly = run_migrations(engine, migrations=repaired)
        assert newly == ["0007_good", "0008_bad"]
        assert executed == ["fixed"]
        assert applied_versions(engine) == [
            *ALL_VERSIONS,
            "0007_good",
            "0008_bad",
        ]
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
    assert empty["pending"] == ALL_VERSIONS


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
            assert body["pending_migrations"] == ALL_VERSIONS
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
    with pytest.raises(ValidationError):
        Settings(_env_file=None, env="prod", admin_token="wingwatch-admin")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, card_confirm_window_minutes=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, card_confirm_window_minutes=2000)
    # 生产环境使用自定义强口令可加载
    assert Settings(_env_file=None, env="prod", admin_token="strong-custom-token").env == "prod"
    assert Settings(_env_file=None, card_confirm_window_minutes=30).card_confirm_window_minutes == 30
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
