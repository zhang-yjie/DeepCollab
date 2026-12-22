"""迭代 12 二期（详细设计 07 §9 任务 4）：projects 多项目切换——单测。

覆盖：
1. 项目 CRUD API：POST 创建（name 必填 / workspace 缺省 data_dir）→ GET 列表（含会话数）
   → PUT 改名/改工作目录 → DELETE 级联清理项目会话
2. 会话绑定：POST /api/conversations {project_id} → conversations.project_id 落库；
   project_id 不存在 → 拒绝；GET /api/conversations?project_id= 按项目过滤 + 响应带 project_id
3. WS 兜底绑定：ensure_conversation(conv_id, project_id) 仅新会话绑定；已存在会话不搬家
4. workspace 语义对齐：_resolve_conv_project——有项目 → (project_info, 项目工作目录)；
   无项目 → (None, data_dir)
5. 项目记忆按项目隔离：GET/PUT /api/project-memory?project_id= → 路径 = <项目工作目录>/.deepcollab/memory/project.md
6. 删除项目不误删孤儿会话（project_id IS NULL）

单测纯机械，0 真实 API 调用。
"""

from conftest import api_headers
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _make_runtime(tmp):
    from backend.memory.store import MemoryManager

    import backend.main as main_mod

    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None
    return main_mod




def test_projects_crud(monkeypatch):
    from fastapi.testclient import TestClient

    tmp = tempfile.mkdtemp(prefix="dc_i12p_proj_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    client = TestClient(__import__("backend.main", fromlist=["app"]).app, headers=api_headers())

    
    r = client.get("/api/projects")
    assert r.json()["projects"] == []

    
    r = client.post("/api/projects", json={"name": "  "})
    assert not r.json().get("ok"), "空名称应拒绝"

    
    ws = os.path.join(tmp, "projA")
    r = client.post("/api/projects", json={"name": "项目A", "workspace": ws})
    assert r.json().get("ok"), r.text
    proj_a = r.json()["project"]
    assert proj_a["workspace"] == os.path.abspath(ws), "workspace 应绝对化存储"

    
    r = client.post("/api/projects", json={"name": "项目B"})
    proj_b = r.json()["project"]
    assert proj_b["workspace"] == tmp, "workspace 缺省应为 data_dir"

    
    r = client.get("/api/projects")
    items = r.json()["projects"]
    assert {p["name"] for p in items} == {"项目A", "项目B"}
    assert all("conversation_count" in p for p in items)

    
    r = client.put(f"/api/projects/{proj_a['id']}", json={"name": "项目A2", "workspace": os.path.join(tmp, "projA2")})
    assert r.json().get("ok"), r.text
    assert r.json()["project"]["name"] == "项目A2"
    assert r.json()["project"]["workspace"] == os.path.abspath(os.path.join(tmp, "projA2"))

    
    r = client.put("/api/projects/not-exist", json={"name": "x"})
    assert not r.json().get("ok")

    
    r = client.delete(f"/api/projects/{proj_b['id']}")
    assert r.json().get("ok"), r.text
    assert all(p["id"] != proj_b["id"] for p in client.get("/api/projects").json()["projects"])




def test_conversations_bind_and_filter(monkeypatch):
    from fastapi.testclient import TestClient

    tmp = tempfile.mkdtemp(prefix="dc_i12p_conv_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    client = TestClient(__import__("backend.main", fromlist=["app"]).app, headers=api_headers())

    r = client.post("/api/projects", json={"name": "P1", "workspace": os.path.join(tmp, "p1")})
    pid = r.json()["project"]["id"]

    
    r = client.post("/api/conversations", json={"project_id": pid})
    assert r.json().get("ok") and r.json()["project_id"] == pid
    conv_id = r.json()["conversation_id"]

    
    r = client.post("/api/conversations", json={"project_id": "ghost"})
    assert not r.json().get("ok"), "不存在项目应拒绝"

    
    r = client.post("/api/conversations", json={})
    assert not r.json().get("ok"), "缺 project_id 应拒绝（会话必须绑定项目）"

    
    r = client.get("/api/conversations")
    all_items = r.json()["conversations"]
    mine = next(c for c in all_items if c["id"] == conv_id)
    assert mine["project_id"] == pid, "响应应带 project_id"

    
    r = client.get(f"/api/conversations?project_id={pid}")
    items = r.json()["conversations"]
    assert {c["id"] for c in items} == {conv_id}, "过滤后只含该项目会话"
    assert all(c["project_id"] == pid for c in items)

    
    r = client.delete(f"/api/projects/{pid}")
    assert r.json().get("ok"), r.text
    r = client.get("/api/conversations")
    ids = {c["id"] for c in r.json()["conversations"]}
    assert conv_id not in ids, "项目会话应级联删除"




def test_ensure_conversation_binds_only_new(monkeypatch):
    """ensure_conversation(conv_id, project_id)：仅新会话绑定；已存在会话不搬家。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_i12p_ensure_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    mm = MemoryManager(data_dir=tmp)
    proj = mm.create_project("P", os.path.join(tmp, "p"))

    
    created = mm.ensure_conversation("c-new", project_id=proj["id"])
    assert created is True
    row = mm.get_conversation("c-new")
    assert row["project_id"] == proj["id"], "新会话应绑定项目"

    
    mm.create_conversation(project_id=None)
    orphan = [c for c in mm.list_conversations() if c["id"] != "c-new"][0]
    created = mm.ensure_conversation(orphan["id"], project_id=proj["id"])
    assert created is False
    assert mm.get_conversation(orphan["id"])["project_id"] is None, "已存在会话不应搬家"

    
    assert mm.ensure_conversation("c-bad", project_id="ghost") is False




def test_resolve_conv_project(monkeypatch):
    """有项目 → (project_info, 项目工作目录)；无项目 → (None, data_dir)。"""
    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_i12p_ws_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    main_mod.memory = __import__("backend.memory.store", fromlist=["MemoryManager"]).MemoryManager(data_dir=tmp)

    
    conv = main_mod.memory.create_conversation()
    info, ws = main_mod._resolve_conv_project(conv["id"])
    assert info is None and ws == tmp

    
    proj = main_mod.memory.create_project("P", os.path.join(tmp, "workspaceA"))
    conv2 = main_mod.memory.create_conversation(project_id=proj["id"])
    info, ws = main_mod._resolve_conv_project(conv2["id"])
    assert info is not None and info["id"] == proj["id"]
    assert ws == os.path.join(tmp, "workspaceA")
    
    
    assert info["project_id"] == proj["id"], "project_info 必须含 project_id 键（消费方键名）"
    assert info["workspace"] == os.path.join(tmp, "workspaceA"), "project_info 含工作目录"

    
    info, ws = main_mod._resolve_conv_project("nope")
    assert info is None and ws == tmp




def test_project_memory_per_project(monkeypatch):
    from fastapi.testclient import TestClient

    tmp = tempfile.mkdtemp(prefix="dc_i12p_mem_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    _make_runtime(tmp)
    client = TestClient(__import__("backend.main", fromlist=["app"]).app, headers=api_headers())

    
    r = client.post("/api/projects", json={"name": "A", "workspace": os.path.join(tmp, "wa")})
    pa = r.json()["project"]["id"]
    r = client.post("/api/projects", json={"name": "B", "workspace": os.path.join(tmp, "wb")})
    pb = r.json()["project"]["id"]

    
    r = client.put("/api/project-memory", json={"project_id": pa, "content": "# A 的记忆"})
    assert r.json().get("ok"), r.text
    path_a = r.json()["path"]
    assert "wa" in path_a.replace("\\", "/"), "项目记忆应落在项目工作目录下"
    assert path_a.replace("\\", "/").endswith(".deepcollab/memory/project.md")

    
    r = client.get(f"/api/project-memory?project_id={pb}")
    assert r.json()["exists"] is False and r.json()["content"] == ""
    assert "wb" in r.json()["path"].replace("\\", "/"), "B 的记忆路径应在 B 的工作目录"

    
    r = client.get(f"/api/project-memory?project_id={pa}")
    assert r.json()["exists"] is True and r.json()["content"] == "# A 的记忆"

    
    r = client.get("/api/project-memory")
    assert r.json()["exists"] is False
    assert r.json()["path"].replace("\\", "/").startswith(tmp.replace("\\", "/")), "缺省路径应在 data_dir"




def test_delete_project_keeps_orphans(monkeypatch):
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_i12p_orphan_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    mm = MemoryManager(data_dir=tmp)
    proj = mm.create_project("P", os.path.join(tmp, "p"))
    mm.create_conversation(project_id=proj["id"])
    mm.create_conversation(project_id=None)  

    mm.delete_project(proj["id"])
    remaining = mm.list_conversations()
    assert len(remaining) == 1 and remaining[0]["project_id"] is None, "孤儿会话应保留"
