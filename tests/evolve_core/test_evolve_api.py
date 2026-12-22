"""金标集 3/10：进化 API 可调用。

验证：POST /api/evolve/apply 接收请求不报错 + 参数校验生效。
"""
import pytest
from conftest import api_headers


@pytest.mark.evolve_core
def test_evolve_apply_missing_params():
    """缺少参数 → 返回 error。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    
    resp = client.post("/api/evolve/apply", headers=api_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] == "error"


@pytest.mark.evolve_core
def test_evolve_apply_empty_plan():
    """空 plan → whitelist_blocked。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.post("/api/evolve/apply", json={
        "conv_id": "test_001",
        "plan": {"changes": []},
    }, headers=api_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert data["status"] in ("whitelist_blocked", "error")


@pytest.mark.evolve_core
def test_evolve_versions():
    """GET /api/evolve/versions 返回版本列表。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/evolve/versions", headers=api_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert "versions" in data
    assert "current_tag" in data


@pytest.mark.evolve_core
def test_evolve_whitelist():
    """GET /api/evolve/whitelist 返回白名单配置。"""
    from backend.main import app
    from fastapi.testclient import TestClient

    client = TestClient(app)
    resp = client.get("/api/evolve/whitelist", headers=api_headers())
    assert resp.status_code == 200
    data = resp.json()
    assert "allowed_roots" in data
    assert isinstance(data["allowed_roots"], list)
