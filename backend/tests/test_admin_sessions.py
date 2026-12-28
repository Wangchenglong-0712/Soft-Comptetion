"""管理员可吊销会话与 TOTP 防重放测试（零网络、内存 SQLite）。"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.api.deps import token_is_admin
from app.config import Settings
from app.main import create_app
from app.models import AdminSession, AdminTotpCounter
from app.runtime import build_runtime
from app.services.admin_auth import (
    create_admin_session_token,
    generate_totp_secret,
    totp_code,
    totp_secret_fingerprint,
)
from app.services.admin_sessions import AdminSessionService


def test_admin_session_login_persists_and_logout_revokes(client, runtime):
    created = client.post(
        "/api/admin/session", json={"token": runtime.settings.admin_token}
    )
    assert created.status_code == 200, created.text
    payload = created.json()
    assert payload["revocable"] is True
    session_token = payload["admin_session_token"]

    with runtime.session_factory() as session:
        rows = session.query(AdminSession).all()
        assert len(rows) == 1
        assert rows[0].actor == "admin"
        assert rows[0].revoked_at is None
        jti = rows[0].jti

    headers = {"X-Admin-Token": session_token}
    assert client.get("/api/orders", headers=headers).status_code == 200
    assert token_is_admin(runtime, session_token) is True

    logout = client.post("/api/admin/logout", headers=headers)
    assert logout.status_code == 200, logout.text
    assert logout.json()["revoked"] is True
    assert client.get("/api/orders", headers=headers).status_code == 401
    assert token_is_admin(runtime, session_token) is False
    with runtime.session_factory() as session:
        row = session.get(AdminSession, jti)
        assert row is not None and row.revoked_at is not None
    # 重复退出：已吊销令牌认证失败，不能再次通过
    again = client.post("/api/admin/logout", headers=headers)
    assert again.status_code == 401


def test_logout_requires_valid_admin_and_raw_token_is_not_revocable(user_client, runtime):
    assert user_client.post("/api/admin/logout").status_code == 401
    # 原始管理员口令不是 v1 会话，接口返回 revoked=false，且口令仍可用
    resp = user_client.post(
        "/api/admin/logout",
        headers={"X-Admin-Token": runtime.settings.admin_token},
    )
    assert resp.status_code == 200
    assert resp.json()["revoked"] is False
    assert (
        user_client.get(
            "/api/orders", headers={"X-Admin-Token": runtime.settings.admin_token}
        ).status_code
        == 200
    )


def test_admin_session_must_exist_in_db(client, runtime):
    # 仅有合法 HMAC 签名但未落库的会话令牌不能使用（防止伪造/遗漏登记）
    forged = create_admin_session_token(runtime.settings, ttl_seconds=3600)
    assert client.get("/api/orders", headers={"X-Admin-Token": forged}).status_code == 401


def test_totp_replay_is_rejected_on_login_and_service(session_factory):
    secret = generate_totp_secret()
    settings = Settings(
        database_url="sqlite://",
        background_sweeper_enabled=False,
        admin_token="strong-admin-token",
        admin_totp_secret=secret,
    )
    runtime = build_runtime(session_factory, settings=settings)
    app = create_app(runtime=runtime)
    with TestClient(app, base_url="https://testserver") as http:
        code = totp_code(secret)
        ok = http.post(
            "/api/admin/session", json={"token": "strong-admin-token", "totp": code}
        )
        assert ok.status_code == 200, ok.text
        replay = http.post(
            "/api/admin/session", json={"token": "strong-admin-token", "totp": code}
        )
        assert replay.status_code == 401
        assert "已使用" in replay.json()["detail"]

    base = 1_700_000_000.0
    secret2 = generate_totp_secret()
    service = AdminSessionService(session_factory)
    code_a = totp_code(secret2, for_time=base)
    assert service.consume_totp(secret2, code_a, for_time=base) == (True, "ok")
    assert service.consume_totp(secret2, code_a, for_time=base) == (False, "replayed")
    code_b = totp_code(secret2, for_time=base + 30)
    assert service.consume_totp(secret2, code_b, for_time=base + 30) == (True, "ok")
    # 旧时间步即使仍在 ±1 窗口内也必须被拒绝
    assert service.consume_totp(secret2, code_a, for_time=base + 30) == (False, "replayed")
    assert service.consume_totp(secret2, "000000", for_time=base) == (False, "invalid")
    with session_factory() as session:
        counter = (
            session.query(AdminTotpCounter)
            .filter_by(fingerprint=totp_secret_fingerprint(secret2))
            .one()
        )
        assert counter.last_counter == int((base + 30) // 30)


def test_admin_session_service_expiry_revoke_and_purge(session_factory, runtime):
    base = 1_700_000_000.0
    clock = {"now": base}
    service = AdminSessionService(session_factory, now_epoch=lambda: clock["now"])
    created = service.create(runtime.settings, actor="alice", ttl_seconds=60)
    assert service.verify(runtime.settings, created["token"]) == "alice"
    assert service.verify(runtime.settings, created["token"], now_epoch=base + 30) == "alice"
    assert service.verify(runtime.settings, created["token"], now_epoch=base + 61) is None
    assert service.revoke(created["token"], now_epoch=base + 10) is True
    assert service.verify(runtime.settings, created["token"], now_epoch=base + 20) is None
    assert service.revoke(created["token"], now_epoch=base + 11) is False
    # 过期超过 1 天的会话被清理
    clock["now"] = base + 10 * 86400
    assert service.purge_expired(older_than_days=1, now_epoch=clock["now"]) >= 1
    with session_factory() as session:
        assert session.query(AdminSession).count() == 0
