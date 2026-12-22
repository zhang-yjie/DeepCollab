# -*- coding: utf-8 -*-
"""记忆项 REST 端点测试：列表分组排序 / 自定义新增（含无项目回落全局）/ 编辑 / 删除 / 确认 / 拒绝 / 鉴权。"""
import tempfile

from fastapi.testclient import TestClient

import backend.main as m
from backend.memory.store import MemoryManager
from backend.orchestration.store import PipelineStore
from conftest import api_headers


def _setup():
    tmp = tempfile.mkdtemp(prefix="dc_mem_api_")
    mm = MemoryManager(tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    now = "2026-01-01T00:00:00+00:00"
    mm.conn.execute(
        "INSERT INTO projects (id, name, workspace, scene, created_at, updated_at) "
        "VALUES ('p1', '测试项目', '', '', ?, ?)",
        (now, now),
    )
    mm.conn.execute(
        "INSERT INTO conversations (id, title, scenario, project_id, created_at, updated_at) "
        "VALUES ('c1', '会话', 'general', 'p1', ?, ?)",
        (now, now),
    )
    mm.conn.execute(
        "INSERT INTO conversations (id, title, scenario, project_id, created_at, updated_at) "
        "VALUES ('c2', '孤儿会话', 'general', NULL, ?, ?)",
        (now, now),
    )
    mm.conn.commit()
    old_m, old_s = m.memory, m.store
    m.memory, m.store = mm, st
    return mm, st, old_m, old_s


def _teardown(old_m, old_s):
    m.memory, m.store = old_m, old_s


def test_list_groups_and_orders():
    """GET：confirmed 全局在前/项目在后（含 project_name），pending 单独分组。"""
    mm, st, om, os_ = _setup()
    try:
        mm.upsert_memory_item("p1", "fact", "主题P", "项目事实", scope="project")
        mm.upsert_memory_item(None, "fact", "主题G", "全局事实", scope="global")
        pid = mm.insert_pending_memory("p1", "fact", "主题Pending", "待确认事实")
        client = TestClient(m.app)
        r = client.get("/api/memory-items", headers=api_headers())
        assert r.status_code == 200
        data = r.json()
        assert data["ok"] is True
        assert [it["scope"] for it in data["confirmed"]] == ["global", "project"]
        assert data["confirmed"][1]["project_name"] == "测试项目"
        assert len(data["pending"]) == 1
        assert data["pending"][0]["id"] == pid
    finally:
        _teardown(om, os_)


def test_list_filters_by_conversation_project():
    """GET?conversation_id=：只返回 scope=global + 该项目的事实，其他项目事实不可见。"""
    mm, st, om, os_ = _setup()
    try:
        mm.conn.execute(
            "INSERT INTO projects (id, name, workspace, scene, created_at, updated_at) "
            "VALUES ('p2', '项目2', '', '', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        mm.conn.execute(
            "INSERT INTO conversations (id, title, scenario, project_id, created_at, updated_at) "
            "VALUES ('c3', '会话2', 'general', 'p2', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        mm.conn.commit()
        mm.upsert_memory_item("p1", "fact", "主题P1", "项目1事实", scope="project")
        mm.upsert_memory_item("p2", "fact", "主题P2", "项目2事实", scope="project")
        mm.upsert_memory_item(None, "fact", "主题G", "全局事实", scope="global")
        mm.insert_pending_memory("p1", "fact", "候选P1", "项目1待确认")
        mm.insert_pending_memory("p2", "fact", "候选P2", "项目2待确认")
        client = TestClient(m.app)
        r1 = client.get("/api/memory-items", headers=api_headers(), params={"conversation_id": "c1"})
        d1 = r1.json()
        assert {it["subject"] for it in d1["confirmed"]} == {"主题P1", "主题G"}
        assert {it["subject"] for it in d1["pending"]} == {"候选P1"}
        r2 = client.get("/api/memory-items", headers=api_headers(), params={"conversation_id": "c3"})
        d2 = r2.json()
        assert {it["subject"] for it in d2["confirmed"]} == {"主题P2", "主题G"}
        assert {it["subject"] for it in d2["pending"]} == {"候选P2"}
    finally:
        _teardown(om, os_)


def test_list_without_conversation_id_returns_all():
    """GET 不带 conversation_id：保持全量兼容（旧行为不变）。"""
    mm, st, om, os_ = _setup()
    try:
        mm.upsert_memory_item("p1", "fact", "主题P1", "项目1事实", scope="project")
        mm.upsert_memory_item(None, "fact", "主题G", "全局事实", scope="global")
        client = TestClient(m.app)
        data = client.get("/api/memory-items", headers=api_headers()).json()
        subjects = {it["subject"] for it in data["confirmed"]}
        assert subjects == {"主题P1", "主题G"}
    finally:
        _teardown(om, os_)


def test_create_custom_fact_project_scope():
    """POST：绑定项目的会话新增事实 → scope=project 且 project_id=p1。"""
    mm, st, om, os_ = _setup()
    try:
        client = TestClient(m.app)
        r = client.post(
            "/api/memory-items",
            headers=api_headers(),
            json={"conversation_id": "c1", "subject": "自定义", "content": "自定义内容", "scope": "project"},
        )
        assert r.status_code == 200
        assert r.json()["ok"] is True
        data = client.get("/api/memory-items", headers=api_headers()).json()
        item = next(it for it in data["confirmed"] if it["content"] == "自定义内容")
        assert item["scope"] == "project"
        assert item["project_id"] == "p1"
        assert item["source_type"] == "user"
    finally:
        _teardown(om, os_)


def test_create_falls_back_global_without_project():
    """POST：无项目绑定的会话（孤儿会话）→ 自动回落 global，project_id=None。"""
    mm, st, om, os_ = _setup()
    try:
        client = TestClient(m.app)
        r = client.post(
            "/api/memory-items",
            headers=api_headers(),
            json={"conversation_id": "c2", "subject": "孤儿", "content": "孤儿内容", "scope": "project"},
        )
        assert r.json()["ok"] is True
        data = client.get("/api/memory-items", headers=api_headers()).json()
        item = next(it for it in data["confirmed"] if it["content"] == "孤儿内容")
        assert item["scope"] == "global"
        assert item["project_id"] is None
    finally:
        _teardown(om, os_)


def test_edit_item():
    """PUT：编辑 subject/content/scope（global 清 project_id）生效。"""
    mm, st, om, os_ = _setup()
    try:
        gid = mm.upsert_memory_item("p1", "fact", "旧主题", "旧内容")
        client = TestClient(m.app)
        r = client.put(
            f"/api/memory-items/{gid}",
            headers=api_headers(),
            json={"conversation_id": "c1", "subject": "新主题", "content": "新内容", "scope": "global"},
        )
        assert r.json()["ok"] is True
        row = mm.conn.execute("SELECT subject, content, scope, project_id FROM memory_items WHERE id=?", (gid,)).fetchone()
        assert row["subject"] == "新主题"
        assert row["content"] == "新内容"
        assert row["scope"] == "global"
        assert row["project_id"] is None
    finally:
        _teardown(om, os_)


def test_delete_retracts():
    """DELETE：撤回后 confirmed 列表不再包含。"""
    mm, st, om, os_ = _setup()
    try:
        gid = mm.upsert_memory_item(None, "fact", "主题D", "待删内容", scope="global")
        client = TestClient(m.app)
        r = client.delete(f"/api/memory-items/{gid}", headers=api_headers())
        assert r.json()["ok"] is True
        data = client.get("/api/memory-items", headers=api_headers()).json()
        assert all(it["id"] != gid for it in data["confirmed"])
    finally:
        _teardown(om, os_)


def test_confirm_and_reject_pending():
    """POST confirm：pending → active（scope 按请求落库）；POST reject：pending 移除。"""
    mm, st, om, os_ = _setup()
    try:
        pid1 = mm.insert_pending_memory(None, "fact", "候选1", "候选内容1", scope="global")
        pid2 = mm.insert_pending_memory("p1", "fact", "候选2", "候选内容2", scope="project")
        client = TestClient(m.app)
        r = client.post(
            f"/api/memory-items/{pid1}/confirm",
            headers=api_headers(),
            json={"conversation_id": "c1", "scope": "global"},
        )
        assert r.json()["ok"] is True
        r2 = client.post(f"/api/memory-items/{pid2}/reject", headers=api_headers())
        assert r2.json()["ok"] is True
        data = client.get("/api/memory-items", headers=api_headers()).json()
        assert all(it["id"] != pid1 for it in data["pending"])
        assert any(it["id"] == pid1 and it["status"] == "active" for it in data["confirmed"])
        assert all(it["id"] != pid2 for it in data["pending"])
        assert all(it["id"] != pid2 for it in data["confirmed"])
    finally:
        _teardown(om, os_)


def test_reject_all_pending_scoped_by_conversation_project():
    """POST reject-all：绑定项目的会话只清该项目+全局候选，其他项目候选保留，返回数量。"""
    mm, st, om, os_ = _setup()
    try:
        mm.conn.execute(
            "INSERT INTO projects (id, name, workspace, scene, created_at, updated_at) "
            "VALUES ('p2', '项目2', '', '', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        mm.conn.execute(
            "INSERT INTO conversations (id, title, scenario, project_id, created_at, updated_at) "
            "VALUES ('c3', '会话2', 'general', 'p2', '2026-01-01T00:00:00+00:00', '2026-01-01T00:00:00+00:00')"
        )
        mm.conn.commit()
        pid_p1 = mm.insert_pending_memory("p1", "fact", "候选P1", "项目1待确认")
        pid_p2 = mm.insert_pending_memory("p2", "fact", "候选P2", "项目2待确认")
        pid_g = mm.insert_pending_memory(None, "fact", "候选G", "全局待确认", scope="global")
        client = TestClient(m.app)
        r = client.post("/api/memory-items/reject-all", headers=api_headers(), json={"conversation_id": "c1"})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        assert r.json()["count"] == 2
        left = {row["id"] for row in mm.conn.execute("SELECT id FROM memory_items WHERE status='pending'").fetchall()}
        assert left == {pid_p2}
        assert {pid_p1, pid_g}.isdisjoint(left)
        r2 = client.post("/api/memory-items/reject-all", headers=api_headers(), json={"conversation_id": "c3"})
        assert r2.json()["count"] == 1
        assert mm.conn.execute("SELECT COUNT(*) AS c FROM memory_items WHERE status='pending'").fetchone()["c"] == 0
    finally:
        _teardown(om, os_)


def test_requires_local_token():
    """无 X-Local-Token → 403（local_token_guard）。"""
    mm, st, om, os_ = _setup()
    try:
        client = TestClient(m.app)
        r = client.get("/api/memory-items")
        assert r.status_code == 403
    finally:
        _teardown(om, os_)
