"""API 冒烟测试：/health 与装配完整性。"""

from fastapi.testclient import TestClient

from app.main import create_app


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


def test_spa_fallback_inactive_without_dist(client):
    """测试环境无前端构建产物：/board 走 404，API 不受影响。"""
    resp = client.get("/board")
    assert resp.status_code == 404
    assert client.get("/api/orders").status_code == 200
