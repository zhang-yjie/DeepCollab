"""同一工作目录项目去重——单测。

背景：create_project 原先无去重检查，同一文件夹可被反复创建为多个项目
（会话分裂 / <workspace>/.deepcollab/memory/project.md 项目记忆互相覆盖）。

本文件回归验证：
1. API 层：同 workspace 重复 POST → 复用已有项目（同 id + already_exists=True），列表不新增
2. 路径归一化：盘符大小写 / 尾斜杠 / `..` 变体视为同一目录
3. PUT 改 workspace 为其他项目占用 → 拒绝（ok=False + 提示占用方）
4. PUT 改 workspace 为自己当前值 → 允许
5. store 层：create_project / find_project_by_workspace 直接调用同样去重

单测纯机械，0 真实 API 调用。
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


def test_api_reuse_existing_on_duplicate_workspace(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_dedup_api_")
    client = _client(monkeypatch, tmp)
    ws = os.path.join(tmp, "proj")

    r1 = client.post("/api/projects", json={"name": "P1", "workspace": ws})
    assert r1.json().get("ok"), r1.text
    proj1 = r1.json()["project"]
    assert not proj1.get("already_exists"), "首次创建不应标记 already_exists"

    r2 = client.post("/api/projects", json={"name": "P2", "workspace": ws})
    assert r2.json().get("ok"), r2.text
    proj2 = r2.json()["project"]
    assert proj2["id"] == proj1["id"], "同目录重复创建应复用已有项目"
    assert proj2.get("already_exists") is True, "复用时应带 already_exists 标记"

    items = client.get("/api/projects").json()["projects"]
    assert len(items) == 1, "同目录不应新增项目条目"


def test_api_normalize_case_and_sep_and_dotdot(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_dedup_norm_")
    client = _client(monkeypatch, tmp)
    ws = os.path.join(tmp, "sub", "proj")
    os.makedirs(ws, exist_ok=True)

    r1 = client.post("/api/projects", json={"name": "P1", "workspace": ws})
    assert r1.json().get("ok"), r1.text
    proj1 = r1.json()["project"]

    variants = []
    if os.name == "nt":
        variants.append(ws.upper())  # 盘符/路径大小写
    variants.append(os.path.join(tmp, "sub", ".", "proj", ".", ""))  # 尾斜杠 + 冗余 .
    variants.append(os.path.join(tmp, "sub", "..", "sub", "proj"))  # .. 冗余

    for v in variants:
        r = client.post("/api/projects", json={"name": "PX", "workspace": v})
        assert r.json().get("ok"), (v, r.text)
        assert r.json()["project"]["id"] == proj1["id"], f"变体应复用同一项目: {v}"
        assert r.json()["project"].get("already_exists") is True

    items = client.get("/api/projects").json()["projects"]
    assert len(items) == 1, "路径变体不应新增条目"


def test_put_workspace_conflict_rejected(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_dedup_put_")
    client = _client(monkeypatch, tmp)
    ws_a = os.path.join(tmp, "wa")
    ws_b = os.path.join(tmp, "wb")

    pa = client.post("/api/projects", json={"name": "A", "workspace": ws_a}).json()["project"]
    pb = client.post("/api/projects", json={"name": "B", "workspace": ws_b}).json()["project"]

    r = client.put(f"/api/projects/{pb['id']}", json={"workspace": ws_a})
    assert not r.json().get("ok"), "改为他人占用的工作目录应拒绝"
    assert "A" in r.json().get("error", ""), "错误信息应提示占用方项目名"

    items = client.get("/api/projects").json()["projects"]
    assert next(p for p in items if p["id"] == pb["id"])["workspace"] == os.path.abspath(ws_b), "被拒绝后 workspace 不应变化"

    r2 = client.put(f"/api/projects/{pb['id']}", json={"workspace": ws_b})
    assert r2.json().get("ok"), "改回自己当前目录应允许"


def test_store_layer_dedup(monkeypatch):
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_dedup_store_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    mm = MemoryManager(data_dir=tmp)
    ws = os.path.join(tmp, "p")

    proj = mm.create_project("P", ws)
    assert not proj.get("already_exists")

    again = mm.create_project("P2", ws)
    assert again["id"] == proj["id"] and again.get("already_exists") is True

    found = mm.find_project_by_workspace(os.path.join(tmp, ".", "p"))
    assert found is not None and found["id"] == proj["id"]

    assert mm.find_project_by_workspace(os.path.join(tmp, "other")) is None