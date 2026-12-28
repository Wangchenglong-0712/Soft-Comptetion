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
    assert body == {"status": "ok", "service": "wingwatch"}


def test_openapi_docs_available(client):
    resp = client.get("/openapi.json")
    assert resp.status_code == 200
    paths = resp.json()["paths"]
    assert "/api/orders" in paths
    assert "/api/cards/{card_id}/confirm" in paths
    assert "/api/demo/inject/{scenario}" in paths
    assert "/api/receipts" in paths
    assert "/api/demo/seed" in paths
    assert "/api/flight/poll" in paths
    # 生产入口（无测试运行时注入）不挂载演示沙箱/Mock 控制路由
    production_paths = create_app().openapi()["paths"]
    assert "/api/orders" in production_paths
    assert "/api/flight/poll" in production_paths
    assert "/api/demo/inject/{scenario}" not in production_paths
    assert "/api/demo/seed" not in production_paths
    assert "/api/sandbox/session" not in production_paths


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
            background_sweeper_enabled=False,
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


def test_runtime_skips_llm_client_when_no_deepseek_key(db_engine):
    """没配 DeepSeek key：不创建 LLM 客户端，解析直接走规则（避免无谓的外网调用/超时等待）。"""
    from sqlalchemy.orm import sessionmaker

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    without_key = build_runtime(
        session_factory,
        settings=Settings(database_url="sqlite://", deepseek_api_key=None),
        with_llm=True,
    )
    assert without_key.parser._llm is None

    empty_key = build_runtime(
        session_factory,
        settings=Settings(database_url="sqlite://", deepseek_api_key=""),
        with_llm=True,
    )
    assert empty_key.parser._llm is None

    with_key = build_runtime(
        session_factory,
        settings=Settings(database_url="sqlite://", deepseek_api_key="sk-test"),
        with_llm=True,
    )
    assert with_key.parser._llm is not None


def test_spa_and_pwa_files_served_when_dist_exists(db_engine, monkeypatch, tmp_path):
    """有构建产物时：/u 回退到 index.html，manifest/icon 正常返回，API 不被回退吞掉。"""
    from sqlalchemy.orm import sessionmaker

    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>wingwatch spa</html>", encoding="utf-8")
    (dist / "manifest.webmanifest").write_text(
        '{"name": "望航", "icons": [{"src": "/icon-192.png"}, {"src": "/icon-512.png"}]}',
        encoding="utf-8",
    )
    (dist / "icon.svg").write_text("<svg></svg>", encoding="utf-8")
    (dist / "icon-192.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (dist / "icon-512.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (dist / "apple-touch-icon.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (dist / "sw.js").write_text("// sw", encoding="utf-8")
    monkeypatch.setattr("app.main.FRONTEND_DIST", dist)

    session_factory = sessionmaker(bind=db_engine, expire_on_commit=False)
    runtime = build_runtime(
        session_factory,
        settings=Settings(
            database_url="sqlite://",
            gaode_api_key=None,
            real_flight_enabled=False,
            background_sweeper_enabled=False,
        ),
    )
    with TestClient(create_app(runtime=runtime)) as spa_client:
        resp = spa_client.get("/u")
        assert resp.status_code == 200 and "wingwatch spa" in resp.text
        manifest = spa_client.get("/manifest.webmanifest")
        assert manifest.status_code == 200
        assert "manifest" in manifest.headers["content-type"]
        assert '"望航"' in manifest.text
        icon = spa_client.get("/icon.svg")
        assert icon.status_code == 200
        assert icon.headers["content-type"].startswith("image/svg+xml")
        for name in ("icon-192.png", "icon-512.png", "apple-touch-icon.png"):
            png = spa_client.get(f"/{name}")
            assert png.status_code == 200, name
            assert png.headers["content-type"].startswith("image/png"), name
        sw = spa_client.get("/sw.js")
        assert sw.status_code == 200
        assert "javascript" in sw.headers["content-type"]
        # 缺失的静态资源必须 404，不能返回 index.html 伪装成功
        assert spa_client.get("/missing-icon.png").status_code == 404
        # API 不被 SPA 回退吞掉：仍按接口鉴权返回 401
        assert spa_client.get("/api/orders").status_code == 401
