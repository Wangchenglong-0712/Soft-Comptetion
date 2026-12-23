"""具名管理员令牌 + 写操作归属审计（与既有主管理员/TOTP/会话令牌兼容）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.deps import token_is_admin
from app.config import Settings
from app.main import create_app
from app.runtime import build_runtime
from app.services.admin_auth import admin_actor_for_token, parse_admin_operators


def test_parse_admin_operators_and_actor_resolution():
    parsed = parse_admin_operators(" alice: token-alice-123 , bob:token-bob-456,bad,short:abc ")
    assert parsed == {"alice": "token-alice-123", "bob": "token-bob-456"}
    settings = Settings(
        database_url="sqlite://",
        admin_token="primary-secret",
        admin_operator_tokens="alice:token-alice-123,bob:token-bob-456",
    )
    assert admin_actor_for_token(settings, "primary-secret") == "admin"
    assert admin_actor_for_token(settings, "token-alice-123") == "alice"
    assert admin_actor_for_token(settings, "token-bob-456") == "bob"
    assert admin_actor_for_token(settings, "wrong-token") is None
    assert admin_actor_for_token(settings, "") is None


def test_operator_tokens_record_write_actions_and_keep_reads_unlogged(session_factory):
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        public_data_enabled=False,
        real_flight_enabled=False,
        quiet_hours_start=None,
        quiet_hours_end=None,
        admin_token="primary-secret",
        admin_operator_tokens="alice:token-alice-123,bob:token-bob-456",
    )
    runtime = build_runtime(session_factory, settings=settings)
    app = create_app(runtime=runtime)
    with TestClient(app) as client:
        alice = {"X-Admin-Token": "token-alice-123"}
        bob = {"X-Admin-Token": "token-bob-456"}

        # 写操作记录操作者；读操作不写归属日志
        assert client.post("/api/ops/outbox/retry", headers=alice).status_code == 200
        assert client.get("/api/ops/outbox", headers=alice).status_code == 200
        assert client.post("/api/ops/outbox/retry", headers=bob).status_code == 200
        # 错误令牌 401 且不落审计
        assert client.post("/api/ops/outbox/retry", headers={"X-Admin-Token": "nope"}).status_code == 401

        actions = client.get("/api/ops/admin-actions?limit=10", headers=alice).json()["actions"]
        assert len(actions) == 2
        assert [item["actor"] for item in actions] == ["bob", "alice"]
        assert all(item["method"] == "POST" for item in actions)
        assert all(item["path"] == "/api/ops/outbox/retry" for item in actions)
        assert all(item["status_code"] == 200 for item in actions)

        # 主管理员仍兼容
        primary = {"X-Admin-Token": "primary-secret"}
        assert client.post("/api/ops/outbox/retry", headers=primary).status_code == 200
        actions = client.get("/api/ops/admin-actions?limit=10", headers=primary).json()["actions"]
        assert actions[0]["actor"] == "admin"
        assert actions[0]["path"] == "/api/ops/outbox/retry"


def test_operator_tokens_require_global_totp_when_configured():
    settings = Settings(
        database_url="sqlite://",
        admin_token="primary-secret",
        admin_operator_tokens="alice:token-alice-123",
        admin_totp_secret="JBSWY3DPEHPK3PXP",
    )
    assert admin_actor_for_token(settings, "token-alice-123", None) is None
    assert admin_actor_for_token(settings, "token-alice-123", "000000") is None
    assert token_is_admin(
        type("RT", (), {"settings": settings})(), "token-alice-123", None
    ) is False
