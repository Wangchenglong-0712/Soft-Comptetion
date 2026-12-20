"""API 冒烟测试：/health 与装配完整性。"""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.runtime import build_runtime


def test_health_returns_ok(client):
    resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body == {"status": "ok", "service": "wait4you"}


def test_openapi_docs_available(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    paths = resp.json()["paths"]
    assert "/api/orders" in paths
    assert "/api/cards/{card_id}/confirm" in paths
    assert "/api/demo/inject/{scenario}" in paths
    assert "/api/receipts" in paths
    assert "/api/demo/seed" in paths


def test_spa_fallback_only_active_with_dist(db_engine, monkeypatch, tmp_path):
    """无前端构建产物时纯 API 模式：/board 404、API 正常（不依赖真实 dist）。"""
    from sqlalchemy.orm import sessionmaker

    monkeypatch.setattr("app.main.FRONTEND_DIST", tmp_path / "no-dist")
    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    runtime = build_runtime(
        session_factory,
        settings=Settings(
            database_url="sqlite://",
            gaode_api_key=None,
            real_flight_enabled=False,
        ),
    )
    with TestClient(create_app(runtime=runtime)) as bare_client:
        assert bare_client.get("/board").status_code == 404
        # 仅自报 user_id 不再放行（401）；匿名注册后凭用户凭证可访问自己的数据
        assert bare_client.get("/api/orders?user_id=u_demo").status_code == 401
        reg = bare_client.post("/api/users/register").json()
        headers = {"X-User-Id": reg["user_id"], "X-User-Secret": reg["user_secret"]}
        assert (
            bare_client.get(f"/api/orders?user_id={reg['user_id']}", headers=headers).status_code
            == 200
        )
