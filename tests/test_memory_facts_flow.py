# -*- coding: utf-8 -*-
"""事实记录闭环 store 层测试：pending 候选插入/确认/拒绝/编辑、全局语义、提取钩子。"""
import asyncio
import tempfile

from backend.core.context import reset_turn_state, set_request_context
from backend.memory.store import MemoryManager


def _mm(tmp=None):
    return MemoryManager(tmp or tempfile.mkdtemp(prefix="dc_facts_flow_"))


def _proj_conv(mm, proj_id="p1", conv_id="c1"):
    now = "2026-01-01T00:00:00+00:00"
    mm.conn.execute(
        "INSERT INTO projects (id, name, workspace, scene, created_at, updated_at) "
        "VALUES (?, '测试项目', '', '', ?, ?)",
        (proj_id, now, now),
    )
    mm.conn.execute(
        "INSERT INTO conversations (id, title, scenario, project_id, created_at, updated_at) "
        "VALUES (?, '会话', 'general', ?, ?, ?)",
        (conv_id, proj_id, now, now),
    )
    mm.conn.commit()


def test_insert_pending_idempotent():
    """同 (project_id, content) 两次插入 pending：第二次去重返回 None，仅 1 条 pending。"""
    mm = _mm()
    id1 = mm.insert_pending_memory("p1", "fact", "主题A", "内容A")
    id2 = mm.insert_pending_memory("p1", "fact", "主题A", "内容A")
    assert id1 is not None
    assert id2 is None
    rows = mm.list_memory_items(project_id="p1", status=["pending"])
    assert len(rows) == 1
    assert rows[0]["status"] == "pending"


def test_confirm_pending_activates_and_supersedes():
    """confirm 后 pending → active；再次 upsert 同 subject 旧项被 superseded。"""
    mm = _mm()
    pid = mm.insert_pending_memory("p1", "convention", "部署方式", "使用 Docker 部署")
    assert mm.confirm_pending_memory(pid, scope="project", project_id="p1") == pid
    actives = [i["status"] for i in mm.list_memory_items(project_id="p1", status="active")]
    assert actives == ["active"]
    # 同 subject 不同 content upsert → 旧 active 置 superseded
    new_id = mm.upsert_memory_item("p1", "convention", "部署方式", "使用 K8s 部署")
    assert new_id != pid
    statuses = {i["id"]: i["status"] for i in mm.list_memory_items(project_id="p1", status=["active", "superseded"])}
    assert statuses[pid] == "superseded"
    assert statuses[new_id] == "active"


def test_confirm_global_scope_null_project():
    """confirm scope='global' → project_id 置 NULL，且 get_active_global_memory_items 可查到。"""
    mm = _mm()
    pid = mm.insert_pending_memory("p1", "preference", "语言", "用户偏好中文", scope="project")
    assert mm.confirm_pending_memory(pid, scope="global", project_id="p1") == pid
    row = mm.conn.execute("SELECT scope, project_id, status FROM memory_items WHERE id=?", (pid,)).fetchone()
    assert row["scope"] == "global"
    assert row["project_id"] is None
    assert row["status"] == "active"
    globals_ = mm.get_active_global_memory_items()
    assert any(i["id"] == pid for i in globals_)


def test_confirm_duplicate_content_rejects_pending():
    """已有 active 同内容：候选插入阶段直接去重（返回 None，源头拦截）。
    防御分支：绕过 insert 直插 pending 行（模拟并发），confirm 时置 rejected 并返回既有 id。"""
    import hashlib
    import uuid

    mm = _mm()
    existing = mm.upsert_memory_item("p1", "fact", "主题X", "相同内容")
    pid = mm.insert_pending_memory("p1", "fact", "主题X", "相同内容")
    assert pid is None
    cid = uuid.uuid4().hex
    ch = hashlib.sha256("相同内容".encode("utf-8")).hexdigest()[:16]
    mm.conn.execute(
        "INSERT INTO memory_items (id, project_id, conversation_id, kind, subject, content, content_hash, "
        "scope, source_type, source_id, confidence, importance, status, valid_from, created_at, updated_at) "
        "VALUES (?, 'p1', NULL, 'fact', '主题X', '相同内容', ?, 'project', 'llm_extract', '', 0.5, 0.5, "
        "'pending', 0, 0, 0)",
        (cid, ch),
    )
    mm.conn.commit()
    got = mm.confirm_pending_memory(cid, scope="project", project_id="p1")
    assert got == existing
    row = mm.conn.execute("SELECT status FROM memory_items WHERE id=?", (cid,)).fetchone()
    assert row["status"] == "rejected"


def test_reject_pending_keeps_audit():
    """reject 后状态为 rejected，不在 active/pending 列表，但可按状态审计列出。"""
    mm = _mm()
    pid = mm.insert_pending_memory("p1", "fact", "主题R", "被拒绝内容")
    assert mm.reject_pending_memory(pid) is True
    assert mm.reject_pending_memory(pid) is False  # 二次拒绝不命中（已非 pending）
    assert mm.list_memory_items(project_id="p1", status=["active", "pending"]) == []
    rejected = mm.list_memory_items(project_id="p1", status="rejected")
    assert any(i["id"] == pid for i in rejected)


def test_upsert_global_null_safe_idempotent():
    """全局事实（project_id=None, scope='global'）同 hash 幂等：两次返回同 id，仅 1 条 active。"""
    mm = _mm()
    id1 = mm.upsert_memory_item(None, "preference", "全局偏好", "喜欢深色主题", scope="global")
    id2 = mm.upsert_memory_item(None, "preference", "全局偏好", "喜欢深色主题", scope="global")
    assert id1 == id2
    assert len(mm.get_active_global_memory_items()) == 1


def test_upsert_splits_global_vs_project():
    """同 hash 不同 scope（全局 vs 项目）不互相去重：各 1 条。"""
    mm = _mm()
    _proj_conv(mm)
    gid = mm.upsert_memory_item(None, "fact", "主题S", "跨项目内容", scope="global")
    pid = mm.upsert_memory_item("p1", "fact", "主题S", "跨项目内容", scope="project")
    assert gid != pid
    assert len(mm.get_active_global_memory_items()) == 1
    assert len(mm.get_active_memory_items("p1")) == 1


def test_list_includes_scope_status_project_name():
    """list_memory_items 返回 scope/status/project_name 等展示字段（LEFT JOIN projects）。"""
    mm = _mm()
    _proj_conv(mm, proj_id="p1")
    mm.upsert_memory_item("p1", "fact", "主题L", "内容L")
    rows = mm.list_memory_items(project_id="p1", status="active")
    assert rows[0]["scope"] == "project"
    assert rows[0]["status"] == "active"
    assert rows[0]["project_name"] == "测试项目"
    assert rows[0]["project_id"] == "p1"


def test_update_memory_item_scope_switch():
    """编辑：改 content/scope；scope 切 global 时清除 project_id。"""
    mm = _mm()
    _proj_conv(mm)
    iid = mm.upsert_memory_item("p1", "fact", "主题U", "旧内容")
    assert mm.update_memory_item(iid, content="新内容", scope="global") is True
    row = mm.conn.execute("SELECT content, scope, project_id, status FROM memory_items WHERE id=?", (iid,)).fetchone()
    assert row["content"] == "新内容"
    assert row["scope"] == "global"
    assert row["project_id"] is None


def test_extract_facts_via_extractor():
    """假 extractor：只收 user 消息，decision/todo 候选被丢弃 → 落 pending 行。"""
    mm = _mm()
    _proj_conv(mm, proj_id="p1", conv_id="c1")

    async def fake_extractor(msgs):
        return [
            {"subject": "技术栈", "content": "后端用 Python", "kind": "decision", "scope": "project", "importance": 0.8},
            {"subject": "语言偏好", "content": "用户喜欢中文回复", "kind": "preference", "scope": "global", "importance": 0.6},
        ]

    mm.fact_extractor = fake_extractor
    msgs = [
        {"role": "user", "content": "后端用什么语言？"},
        {"role": "assistant", "content": "后端用 Python。"},
        {"role": "tool", "content": "[tool: 结果占位]"},
    ]
    out = asyncio.run(mm._extract_fact_candidates("c1", msgs))
    assert len(out) == 1
    assert out[0]["kind"] == "preference"
    assert all(i["scope"] == "project" and i["project_id"] == "p1" for i in out)
    taken = mm.take_last_fact_candidates()
    assert len(taken) == 1
    assert all(i["scope"] == "project" for i in taken)
    assert mm.take_last_fact_candidates() == []
    pending = mm.list_memory_items(project_id="p1", status="pending")
    assert len(pending) == 1
    assert all(p["scope"] == "project" for p in pending)


def test_extract_feeds_only_user_messages():
    """提取入口只把 user 消息交给提取器，assistant/tool 内容不参与。"""
    mm = _mm()
    _proj_conv(mm, proj_id="p1", conv_id="c1")
    seen = []

    async def fake_extractor(msgs):
        seen.extend(msgs)
        return []

    mm.fact_extractor = fake_extractor
    msgs = [
        {"role": "user", "content": "用户叫 perry"},
        {"role": "assistant", "content": "后端用 Python"},
        {"role": "tool", "content": "工具结果"},
    ]
    asyncio.run(mm._extract_fact_candidates("c1", msgs))
    assert seen == [{"role": "user", "content": "用户叫 perry"}]


def test_extract_caps_candidates_at_five():
    """候选上限默认 5：提取器返回 8 条只落 5 条。"""
    mm = _mm()
    _proj_conv(mm, proj_id="p1", conv_id="c1")

    async def fake_extractor(msgs):
        return [{"subject": f"S{i}", "content": f"内容{i}", "kind": "fact"} for i in range(8)]

    mm.fact_extractor = fake_extractor
    out = asyncio.run(mm._extract_fact_candidates("c1", [{"role": "user", "content": "hi"}]))
    assert len(out) == 5


def test_extract_no_extractor_returns_empty():
    """无 fact_extractor 注入 → 返回 [] 且不落库。"""
    mm = _mm()
    _proj_conv(mm, conv_id="c1")
    out = asyncio.run(mm._extract_fact_candidates("c1", [{"role": "user", "content": "你好"}]))
    assert out == []
    assert mm.list_memory_items(status="pending") == []


def test_startup_inject_extractor_and_switch_off_skips():
    """main.py startup 同款注入：注入成功（真实提取链可用）且 facts_extract=False 时不提取。"""
    from backend.memory.fact_extractor import make_llm_fact_extractor

    class FakeLLM:
        async def stream_chat(self, **kwargs):
            yield ("content", '[{"subject": "S", "content": "C", "kind": "fact", "scope": "project"}]')

    # 注入成功：开关默认开 → 真实 make_llm_fact_extractor 链路产出 1 条 pending
    mm = _mm()
    _proj_conv(mm, conv_id="c1")
    mm.fact_extractor = make_llm_fact_extractor(FakeLLM(), {})
    assert callable(mm.fact_extractor)
    out = asyncio.run(mm._extract_fact_candidates("c1", [{"role": "user", "content": "后端用什么"}]))
    assert len(out) == 1
    assert mm.list_memory_items(project_id="p1", status="pending")

    # 开关关闭 → 跳过提取，不落库
    mm2 = _mm()
    _proj_conv(mm2, conv_id="c1")
    mm2.fact_extractor = make_llm_fact_extractor(FakeLLM(), {})
    set_request_context(config={"context": {"facts_extract": False}})
    try:
        out2 = asyncio.run(mm2._extract_fact_candidates("c1", [{"role": "user", "content": "你好"}]))
        assert out2 == []
        assert mm2.list_memory_items(status="pending") == []
    finally:
        reset_turn_state()


def test_extract_respects_facts_extract_off():
    """context.facts_extract=False → 跳过提取。"""
    mm = _mm()
    _proj_conv(mm, conv_id="c1")
    set_request_context(config={"context": {"facts_extract": False}})
    try:
        mm.fact_extractor = lambda msgs: []

        async def fake_extractor(msgs):
            return [{"subject": "S", "content": "C"}]

        mm.fact_extractor = fake_extractor
        out = asyncio.run(mm._extract_fact_candidates("c1", [{"role": "user", "content": "你好"}]))
        assert out == []
        assert mm.list_memory_items(status="pending") == []
    finally:
        reset_turn_state()


def test_extract_extractor_error_safe():
    """extractor 抛异常 → 返回 [] 不抛（best-effort）。"""
    mm = _mm()
    _proj_conv(mm, conv_id="c1")

    async def bad_extractor(msgs):
        raise RuntimeError("boom")

    mm.fact_extractor = bad_extractor
    out = asyncio.run(mm._extract_fact_candidates("c1", [{"role": "user", "content": "hi"}]))
    assert out == []
