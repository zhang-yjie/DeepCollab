"""金标集 1/10：Health 端点可响应。

验证：GET /api/health 返回 200 + status=ok ——进化机制依赖此端点做重启后健康检查。
"""
import pytest
from conftest import api_headers


@pytest.mark.evolve_core
def test_health_ok():
    """健康检查端点返回 200。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/health", headers=api_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "ok"
    assert "version" in data


@pytest.mark.evolve_core
def test_health_uptime():
    """健康检查返回 uptime_seconds。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/health", headers=api_headers())
    data = resp.json()
    assert data["uptime_seconds"] >= 0
