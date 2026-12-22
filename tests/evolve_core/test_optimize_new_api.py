"""金标集：侧栏「系统优化」一级菜单「+」——空白优化会话 API（POST /api/optimize/new）。

覆盖：
1. 缺 project_id → 拒绝
2. 项目不存在 → 拒绝
3. 完整流程：建项目 → 新建空白优化会话 → skill=optimization →
   出现在 /api/optimize/reports（系统优化菜单列表）
4. 场景绑定：新建优化会话绑定「软件开发」（programming，v3.88 用户拍板：
   系统优化会话按软件开发类场景处理，不再绑定系统优化内置场景；
   此前 v3.7x 绑定 system-optimization，再早继承项目场景）

测试数据隔离：tempfile.mkdtemp + SUPERGUY_DATA_DIR，backend/data 零污染。
"""

from conftest import api_headers

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _make_runtime(tmp):
    from backend.memory.store import MemoryManager

    import backend.main as main_mod

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    return main_mod


def _client(monkeypatch, tmp):
    from fastapi.testclient import TestClient

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    return TestClient(__import__("backend.main", fromlist=["app"]).app, headers=api_headers())


def test_optimize_new_requires_project(monkeypatch):
    """缺 project_id → ok=False。"""
    tmp = tempfile.mkdtemp(prefix="dc_opt_")
    client = _client(monkeypatch, tmp)
    r = client.post("/api/optimize/new", json={})
    assert r.status_code == 200
    data = r.json()
    assert data.get("ok") is False
    assert data.get("message")


def test_optimize_new_rejects_unknown_project(monkeypatch):
    """project_id 不存在 → ok=False。"""
    tmp = tempfile.mkdtemp(prefix="dc_opt_")
    client = _client(monkeypatch, tmp)
    r = client.post("/api/optimize/new", json={"project_id": "no-such-project"})
    data = r.json()
    assert data.get("ok") is False


def test_optimize_new_creates_report_session(monkeypatch):
    """建项目 → 新建优化会话 → skill=optimization → 出现在 /api/optimize/reports。"""
    tmp = tempfile.mkdtemp(prefix="dc_opt_")
    client = _client(monkeypatch, tmp)

    r = client.post("/api/projects", json={"name": "优化测试项目", "workspace": tmp})
    proj = r.json()["project"]

    r = client.post("/api/optimize/new", json={"project_id": proj["id"]})
    data = r.json()
    assert data.get("ok") is True
    conv_id = data["conversation_id"]

    reports = client.get("/api/optimize/reports").json()["reports"]
    assert any(x["id"] == conv_id for x in reports), "新优化会话应出现在系统优化菜单列表"

    convs = client.get("/api/conversations").json()["conversations"]
    mine = [c for c in convs if c["id"] == conv_id]
    assert mine and mine[0].get("skill") == "optimization", "新会话应带 skill=optimization 标记"
    assert mine[0].get("project_id") == proj["id"]


def test_optimize_new_binds_software_dev_scene(monkeypatch):
    """新建优化会话 → 绑定「软件开发」（expertise=programming，v3.88），
    与项目场景无关。"""
    tmp = tempfile.mkdtemp(prefix="dc_opt_")
    client = _client(monkeypatch, tmp)

    r = client.post("/api/projects", json={"name": "带场景项目", "workspace": tmp, "scene": "programming"})
    proj = r.json()["project"]

    r = client.post("/api/optimize/new", json={"project_id": proj["id"]})
    data = r.json()
    assert data.get("ok") is True
    assert data.get("scene") == "软件开发", "返回场景应为软件开发"
    conv_id = data["conversation_id"]

    convs = client.get("/api/conversations").json()["conversations"]
    mine = [c for c in convs if c["id"] == conv_id][0]
    assert mine.get("expertise") == ["programming"], "应绑定软件开发场景 expertise"
