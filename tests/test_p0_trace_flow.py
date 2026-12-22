# -*- coding: utf-8 -*-
"""第二批测试计划 #16：操作流水视图（会话/任务级审计）——后端部分（缺口 C12/P2，F6）。

覆盖：
1. /api/trace 端点：trace 事件按会话升序返回 + summary 汇总（未挂载缺口已补）
2. 与 /api/stats 一致性抽查：trace 聚合的 LLM 调用数/tokens 与 /api/stats 记账一致
3. 归档行含思维链可追溯：折叠/压缩后 archived 行 content + reasoning_content 全保留、
   search_messages 可检索（P4 可追溯）
4. 未知会话 trace → 空 events 不报错

单测纯机械（trace_event 入缓冲 + flush_once 落库），0 真实 API 调用。
"""
from conftest import api_headers
import asyncio
import json
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def _enable_trace(monkeypatch):
    import backend.trace as trace

    monkeypatch.setattr(trace, "_enabled", True)
    monkeypatch.setattr(trace, "_full_payload", True)


def test_api_trace_returns_events_and_summary(monkeypatch):
    """/api/trace：事件升序 + summary 汇总；与 trace 库内容一致。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    import backend.trace as trace

    tmp = tempfile.mkdtemp(prefix="dc_p0_tr_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    _enable_trace(monkeypatch)
    conv_id = "conv-trace-1"
    
    trace.trace_event("llm_request", conv_id=conv_id, model="deepseek-v4-flash", request_id="r1")
    trace.trace_event("llm_response", conv_id=conv_id, model="deepseek-v4-flash",
                      usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                      elapsed_ms=1200, request_id="r1")
    asyncio.run(trace.flush_once())

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get(f"/api/trace?conv_id={conv_id}")
    assert r.status_code == 200
    data = r.json()
    kinds = [e["kind"] for e in data["events"]]
    assert kinds == ["llm_request", "llm_response"], f"事件应按 seq 升序，实际 {kinds}"
    assert data["summary"]["llm_calls"] == 1, "summary 应聚合 LLM 调用数"
    assert data["summary"]["total_tokens"] == 150, "summary 应聚合 tokens"
    
    r2 = client.get("/api/trace?conv_id=no-such-conv")
    assert r2.json()["events"] == []


def test_api_trace_vs_stats_consistency(monkeypatch):
    """一致性抽查：/api/trace 聚合的 tokens 与 /api/stats 记账一致（同一 usage 数据源）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    import backend.trace as trace

    tmp = tempfile.mkdtemp(prefix="dc_p0_tr2_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    main_mod.memory = mm
    main_mod.store = st

    _enable_trace(monkeypatch)
    conv = mm.create_conversation()
    conv_id = conv["id"]

    
    usage = {"prompt_tokens": 300, "completion_tokens": 120, "total_tokens": 420}
    state = PipelineState(conv_id=conv_id, mode="solo")
    from backend.orchestration.budget import record_cost
    record_cost(state, "main", "deepseek-v4-flash", usage)
    st.save(state)

    trace.trace_event("llm_request", conv_id=conv_id, model="deepseek-v4-flash", request_id="r2")
    trace.trace_event("llm_response", conv_id=conv_id, model="deepseek-v4-flash",
                      usage=usage, elapsed_ms=800, request_id="r2")
    asyncio.run(trace.flush_once())

    client = TestClient(main_mod.app, headers=api_headers())
    tr = client.get(f"/api/trace?conv_id={conv_id}").json()
    sts = client.get(f"/api/stats?conv_id={conv_id}").json()

    assert tr["summary"]["total_tokens"] == 420
    assert sts["tokens_total"] == 420, "stats 记账 = 300+120（与 trace 同源）"
    assert tr["summary"]["llm_calls"] == 1


def test_archived_rows_keep_reasoning_chain(tmp_path):
    """归档行含思维链可追溯：折叠后 archived 行 content + reasoning_content 全保留。"""
    from backend.memory.store import MemoryManager
    from backend.core.context import config_var

    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()
    conv_id = conv["id"]
    for i in range(1, 5):
        mm.add_message(conv_id, "user", f"第 {i} 个问题", msg_type="normal", source="direct", speaker="user")
        mm.add_message(conv_id, "assistant", f"第 {i} 个回答", msg_type="normal", source="direct",
                       speaker="main", reasoning_content=f"思维链-{i}")

    tok = config_var.set({"context": {"compress_turns": 2, "compress_ratio": 0.5, "max_context_tokens": 600000,
                                     "summary_pyramid": False}})
    try:
        asyncio.run(mm.force_compress(conv_id))
    finally:
        config_var.reset(tok)

    
    rows = mm.conn.execute(
        "SELECT content, reasoning_content FROM messages WHERE conversation_id=? AND msg_type='archived' ORDER BY id",
        (conv_id,),
    ).fetchall()
    assert rows, "折叠区应归档"
    assert any("思维链-1" in (r[1] or "") for r in rows), "归档行思维链应保留"
    assert any("第 1 个回答" in (r[0] or "") for r in rows), "归档行原文应保留"

    
    hits = mm.search_messages(conv_id, "第 1 个回答")
    assert any("第 1 个回答" in (h.get("content") or "") for h in hits), "归档行应可检索"


def test_api_replay_pairs_llm_turns(monkeypatch):
    """/api/replay（8-13 回放 + 2026-08-09「LLM 交互」数据源）：llm_request↔llm_response
    按 request_id 配对，输入 messages 从 truncate_messages 摘要 dict 提取（修复前恒为空）；
    detail=0 裁剪完整内容、detail=1 返回全量。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    import backend.trace as trace

    tmp = tempfile.mkdtemp(prefix="dc_p0_rp_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    _enable_trace(monkeypatch)
    conv_id = "conv-replay-1"
    
    trace.trace_event(
        "llm_request", conv_id=conv_id, model="deepseek-v4-flash", request_id="r1", role="main",
        messages={"count": 2, "messages": [
            {"role": "system", "content": "系统提示词"},
            {"role": "user", "content": "用户输入内容"},
        ], "est_tokens": 12},
    )
    trace.trace_event(
        "llm_response", conv_id=conv_id, model="deepseek-v4-flash", request_id="r1", role="main",
        content="模型回复内容", reasoning="思维链内容",
        tool_calls=[{"name": "file_list"}],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        elapsed_ms=800,
    )
    
    trace.trace_event("tool_event", conv_id=conv_id, name="file_list", status="done")
    asyncio.run(trace.flush_once())

    client = TestClient(main_mod.app, headers=api_headers())

    
    full = client.get("/api/replay", params={"conv_id": conv_id, "detail": 1}).json()
    assert "error" not in full
    turns = full["turns"]
    assert len(turns) == 1, f"1 次 LLM 调用应配对为 1 组，实际 {len(turns)}"
    t = turns[0]
    assert t["request_id"] == "r1"
    assert t["model"] == "deepseek-v4-flash"
    assert t["role"] == "main"
    assert t["messages"] == [
        {"role": "system", "content": "系统提示词"},
        {"role": "user", "content": "用户输入内容"},
    ], "输入 messages 应从摘要 dict 提取"
    assert t["response_text"] == "模型回复内容"
    assert t["reasoning"] == "思维链内容"
    assert t["tool_calls"] == [{"name": "file_list"}]
    assert t["usage"]["total_tokens"] == 15
    assert t["elapsed_ms"] == 800

    
    meta = client.get("/api/replay", params={"conv_id": conv_id, "detail": 0}).json()
    m = meta["turns"][0]
    assert "messages" not in m
    assert "reasoning" not in m
    assert "tool_calls" not in m
    assert m["request_id"] == "r1"
    assert m["elapsed_ms"] == 800

    
    empty = client.get("/api/replay", params={"conv_id": "no-such-conv", "detail": 1}).json()
    assert empty["turns"] == []
