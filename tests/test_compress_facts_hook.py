# -*- coding: utf-8 -*-
"""压缩链路事实提取挂钩测试：pyramid 压缩 / reset_fold / 提取异常不阻塞 / manual_fold WS 推送。"""
import asyncio
import tempfile

from backend.core.context import reset_turn_state, set_request_context
from backend.memory.store import MemoryManager
from backend.orchestration.state import PipelineState
from backend.orchestration.store import PipelineStore


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _mk_mm(tmp):
    return MemoryManager(tmp)


def _seed_conv(mm, conv_id="c1", user_turns=12, proj_id="p1"):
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
    for i in range(user_turns):
        mm.add_message(conv_id, "user", f"问题{i}", msg_type="normal", source="direct")
        mm.add_message(conv_id, "assistant", f"回答{i}", msg_type="normal", source="direct")
    mm.conn.commit()


def test_pyramid_compress_produces_candidates():
    """自动压缩（pyramid 默认路径）后：候选落 pending 且 take_last_fact_candidates 可取出。"""
    mm = _mk_mm(tempfile.mkdtemp(prefix="dc_pyramid_facts_"))
    _seed_conv(mm, user_turns=12)
    set_request_context(config={})
    try:
        async def fake_summary(msgs, style=None):
            return "摘要内容"

        async def fake_extract(msgs):
            return [
                {"subject": "姓名", "content": "用户叫 perry", "kind": "fact", "scope": "project", "importance": 0.8},
                {"subject": "语言偏好", "content": "用户偏好中文回复", "kind": "preference", "scope": "global", "importance": 0.6},
            ]

        mm.summarizer = fake_summary
        mm.fact_extractor = fake_extract
        summary = asyncio.run(mm.compress_after_turn("c1"))
        assert summary
        cands = mm.take_last_fact_candidates()
        assert len(cands) == 2
        assert all(c["scope"] == "project" and c["project_id"] == "p1" for c in cands)
        pending = mm.list_memory_items(status="pending")
        assert len(pending) == 2
        assert all(p["scope"] == "project" for p in pending)
        assert mm.take_last_fact_candidates() == []
    finally:
        reset_turn_state()


def test_reset_fold_produces_candidates():
    """手动深度折叠（reset_fold）后同样提取候选。"""
    mm = _mk_mm(tempfile.mkdtemp(prefix="dc_fold_facts_"))
    _seed_conv(mm, user_turns=4)
    set_request_context(config={})
    try:
        async def fake_summary(msgs, style=None):
            return "reset 摘要"

        async def fake_extract(msgs):
            return [{"subject": "S", "content": "折叠候选内容", "kind": "fact", "scope": "project", "importance": 0.5}]

        mm.summarizer = fake_summary
        mm.fact_extractor = fake_extract
        summary = asyncio.run(mm.reset_fold("c1"))
        assert summary
        cands = mm.take_last_fact_candidates()
        assert len(cands) == 1
        assert cands[0]["content"] == "折叠候选内容"
    finally:
        reset_turn_state()


def test_extract_error_does_not_block_compress():
    """提取器抛异常：压缩照常返回摘要，候选为空（best-effort）。"""
    mm = _mk_mm(tempfile.mkdtemp(prefix="dc_facts_err_"))
    _seed_conv(mm, user_turns=12)
    set_request_context(config={})
    try:
        async def fake_summary(msgs, style=None):
            return "摘要内容"

        async def bad_extract(msgs):
            raise RuntimeError("extractor boom")

        mm.summarizer = fake_summary
        mm.fact_extractor = bad_extract
        summary = asyncio.run(mm.compress_after_turn("c1"))
        assert summary and summary.startswith("摘要内容")
        assert mm.take_last_fact_candidates() == []
    finally:
        reset_turn_state()


def test_manual_fold_emits_fact_candidates():
    """_handle_manual_fold：折叠成功后经 WS 推送 fact_candidates 事件（fake ws 捕获）。"""
    import backend.main as m

    mm = _mk_mm(tempfile.mkdtemp(prefix="dc_manual_facts_"))
    _seed_conv(mm, conv_id="c1", user_turns=4)
    st = PipelineStore(mm.conn, mm.conn_lock)
    st.save(PipelineState(conv_id="c1"))
    ws = FakeWs()
    old_memory, old_store = m.memory, m.store
    m.memory, m.store = mm, st
    try:
        async def fake_extract(msgs):
            return [{"subject": "折叠事实", "content": "手动折叠提取的候选", "kind": "fact", "scope": "project", "importance": 0.5}]

        mm.fact_extractor = fake_extract
        asyncio.run(m._handle_manual_fold(ws, {"conversation_id": "c1"}))
    finally:
        m.memory, m.store = old_memory, old_store
    assert any(ev.get("type") == "manual_fold_result" for ev in ws.sent)
    fc = [ev for ev in ws.sent if ev.get("type") == "fact_candidates"]
    assert fc
    assert len(fc[0].get("items") or []) == 1
