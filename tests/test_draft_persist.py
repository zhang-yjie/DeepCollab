# -*- coding: utf-8 -*-
import asyncio
import os
import sys
import types

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_ROOT not in sys.path:
    sys.path.insert(0, BACKEND_ROOT)

import pytest  # noqa: E402

from backend.memory.store import MemoryManager  # noqa: E402
from backend.orchestration import draft_registry as dr  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_registry():
    dr._DRAFTS.clear()
    dr._MEMORY = None
    yield
    dr._DRAFTS.clear()
    dr._MEMORY = None


def test_draft_upsert_and_finalize_fts(tmp_path):
    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()["id"]
    mid1 = mm.upsert_draft_message(conv, "正文片段A", reasoning_content="思考A", speaker="main")
    assert mid1
    rows = mm.get_messages(conv)
    assert len(rows) == 1
    assert rows[0]["msg_type"] == "draft"
    assert rows[0]["reasoning_content"] == "思考A"
    fts_cnt = mm.conn.execute(
        "SELECT COUNT(*) FROM message_fts WHERE rowid = ?", (mid1,)
    ).fetchone()[0]
    assert fts_cnt == 0
    mid2 = mm.upsert_draft_message(conv, "正文片段A续", reasoning_content="思考A续")
    assert mid2 == mid1
    ok = mm.finalize_draft_message(mid1, "最终正文", reasoning_content="完整思考", msg_type="normal")
    assert ok
    rows = mm.get_messages(conv)
    assert rows[0]["msg_type"] == "normal"
    assert rows[0]["content"] == "最终正文"
    fts_cnt = mm.conn.execute(
        "SELECT COUNT(*) FROM message_fts WHERE rowid = ?", (mid1,)
    ).fetchone()[0]
    assert fts_cnt == 1
    assert not mm.finalize_draft_message(mid1, "再次定稿", msg_type="interrupted")


def test_draft_startup_cleanup_to_interrupted(tmp_path):
    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()["id"]
    mid = mm.upsert_draft_message(conv, "崩溃前草稿", reasoning_content="残留思考")
    assert mid
    mm2 = MemoryManager(data_dir=str(tmp_path))
    rows = mm2.get_messages(conv)
    assert rows[0]["msg_type"] == "interrupted"
    assert rows[0]["content"] == "崩溃前草稿"
    fts_cnt = mm2.conn.execute(
        "SELECT COUNT(*) FROM message_fts WHERE rowid = ?", (mid,)
    ).fetchone()[0]
    assert fts_cnt == 1


class FakeMem:
    def __init__(self):
        self.upserts = []
        self._next = 100

    def upsert_draft_message(self, conv_id, content, reasoning_content="", speaker="", client_msg_id=""):
        self.upserts.append({"conv": conv_id, "content": content, "reasoning": reasoning_content})
        self._next += 1
        return self._next


def test_registry_throttle_bytes(tmp_path):
    fake = FakeMem()
    dr.bind_memory(fake)
    dr.register("c1", lambda: ("正文" * 10, "思考" * 10), speaker="main")
    dr.mark_dirty("c1", 100)
    assert not fake.upserts
    assert dr.is_pending("c1")
    dr.mark_dirty("c1", 3000)
    assert len(fake.upserts) == 1
    assert not dr.is_pending("c1")
    dr.mark_dirty("c1", 10)
    assert len(fake.upserts) == 1
    e = dr.get_entry("c1")
    e["last_flush"] = 0.0
    dr.mark_dirty("c1", 10)
    assert len(fake.upserts) == 2


def test_registry_flush_all_and_unregister():
    fake = FakeMem()
    dr.bind_memory(fake)
    dr.register("cA", lambda: ("内容A", "思考A"), speaker="main")
    dr.register("cB", lambda: ("内容B", ""), speaker="worker")
    n = dr.flush_all()
    assert n == 2
    assert len(fake.upserts) == 2
    assert dr.flush_all() == 2
    assert len(fake.upserts) == 4
    dr.unregister("cA")
    assert dr.get_entry("cA") is None


def test_registry_empty_content_and_bad_getter():
    fake = FakeMem()
    dr.bind_memory(fake)
    dr.register("cEmpty", lambda: ("", ""), speaker="main")
    assert not dr.flush_conv("cEmpty")
    assert not fake.upserts

    def boom():
        raise RuntimeError("x")

    dr.register("cBoom", boom, speaker="main")
    assert not dr.flush_conv("cBoom")
    assert not fake.upserts

    dr.bind_memory(None)
    dr.register("cNoMem", lambda: ("内容", ""), speaker="main")
    assert not dr.flush_conv("cNoMem")


def test_fsm_finish_turn_finalizes_draft():
    from backend.orchestration.fsm import FsmContext, _finish_turn

    calls = {}

    class FakeMemory:
        def finalize_draft_message(self, msg_id, content, reasoning_content="", msg_type="normal", **kw):
            calls["finalize"] = {"id": msg_id, "content": content, "type": msg_type}
            return True

        def add_message(self, *a, **k):
            calls["add"] = k

    class FakeWS:
        async def send_json(self, payload):
            pass

    conv = "cFinish"
    dr.register(conv, lambda: ("草稿正文", "草稿思考"), speaker="main")
    dr.get_entry(conv)["msg_id"] = 77
    state = types.SimpleNamespace(
        conv_id=conv, mode="solo", cost_total=0.0, tokens_by_role={},
        anchor_stats={}, plan_review_verdicts=[], deliver_review_verdicts=[],
        test_list=None, deliverables=[], _turn_t0=None,
    )
    ctx = FsmContext(websocket=FakeWS(), memory=FakeMemory(), llm_manager=None, config={}, conv_id=conv)
    asyncio.run(_finish_turn(state, ctx, {"text": "最终正文", "reasoning": "最终思考"}))
    assert calls["finalize"]["id"] == 77
    assert calls["finalize"]["content"] == "最终正文"
    assert calls["finalize"]["type"] == "normal"
    assert "add" not in calls
    assert dr.get_entry(conv) is None


def test_fsm_abort_thinking_only_finalize(monkeypatch):
    from backend.orchestration import fsm
    import backend.orchestration.role_runner as rr

    calls = {}

    class FakeMemory:
        def upsert_draft_message(self, conv_id, content, reasoning_content="", speaker="", client_msg_id=""):
            calls["upsert"] = {"conv": conv_id, "content": content, "reasoning": reasoning_content}
            return 556

        def finalize_draft_message(self, msg_id, content, reasoning_content="", msg_type="normal", **kw):
            calls["finalize"] = {"id": msg_id, "content": content, "type": msg_type}
            return True

        def add_message(self, *a, **k):
            calls["add"] = k

    conv = "cAbort"
    holder = {"text": "", "reason": "正在思考问题"}
    dr.register(conv, lambda: (holder["text"], holder["reason"]), speaker="main")
    dr.get_entry(conv)["msg_id"] = 555
    state = types.SimpleNamespace(
        conv_id=conv, mode="solo", cost_total=0.0, tokens_by_role={},
        anchor_stats={}, deliverables=[], abort_reason="user",
        active_role="main", turn_done=False, gate=None,
    )
    mem = FakeMemory()
    dr.bind_memory(mem)
    ctx = fsm.FsmContext(websocket=None, memory=mem, llm_manager=None, config={}, conv_id=conv)

    async def fake_run_role_turn(state, ctx, rc, msgs, tools, **kw):
        return {"text": "", "reasoning": "正在思考问题", "tool_results": [], "usage": None, "stopped": True}

    monkeypatch.setattr(rr, "run_role_turn", fake_run_role_turn)
    monkeypatch.setattr(
        fsm, "build_role_context",
        lambda *a, **k: types.SimpleNamespace(role="main", reasoning_effort="", model="m", api_key="k", base_url="u"),
    )
    monkeypatch.setattr(fsm, "build_messages", lambda *a, **k: [])
    monkeypatch.setattr(fsm, "_tools_for_ctx", lambda *a, **k: [])
    asyncio.run(fsm._run_autonomy(state, ctx, None))
    assert calls["finalize"]["type"] == "interrupted"
    assert calls["finalize"]["id"] == 556
    assert calls["finalize"]["content"] == ""
    assert "add" not in calls
    assert dr.get_entry(conv) is None
 
 
def test_startup_binds_memory_manager(tmp_path, monkeypatch): 
    '''Startup binds draft_registry to MemoryManager -- case 12.''' 
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path)) 
    import backend.main as main_mod 
    from fastapi.testclient import TestClient 
    from conftest import api_headers 
 
    with TestClient(main_mod.app, headers=api_headers()): 
        assert isinstance(dr._MEMORY, MemoryManager) 
        assert dr._MEMORY is main_mod.memory 
 
 
def test_preclose_flush_endpoint_ok_and_idempotent(tmp_path, monkeypatch): 
    '''Pre-close flush endpoint returns ok+flushed; repeated calls stay idempotent -- case 11.''' 
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path)) 
    import backend.main as main_mod 
    from fastapi.testclient import TestClient 
    from conftest import api_headers 
 
    with TestClient(main_mod.app, headers=api_headers()) as client: 
        mm = main_mod.memory 
        conv = mm.create_conversation()["id"] 
        dr.register(conv, lambda: ("draft body", "draft reasoning"), speaker="main") 
        r = client.post("/api/shutdown-flush")
        assert r.status_code == 200 
        body = r.json() 
        assert body["ok"] is True 
        assert body["flushed"] == 1
        rows = mm.get_messages(conv)
        assert rows[-1]["msg_type"] == "draft"
        assert rows[-1]["content"] == "draft body"
        r2 = client.post("/api/shutdown-flush")
        assert r2.status_code == 200
        assert r2.json()["ok"] is True
        dr.unregister(conv)
