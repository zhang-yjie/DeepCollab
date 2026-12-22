# -*- coding: utf-8 -*-
"""test_iter17_observability.py — 差距 4（评审记录 02 §四-4）：可观测性指标。

覆盖：
1. metrics 计数：事件/模式/护栏/LLM/预算告警/断线
2. Prometheus 文本渲染格式合法（# HELP/# TYPE + label 行）
3. JSON 快照结构
4. /api/metrics 端点（prometheus 文本 + json 两种格式）
5. emit 埋点接线：emit 后事件计数 +1、mode_decided 模式分布 +1
6. 护栏埋点接线：空转守卫命中 → dc_guard_reject_total{reason="repeat_guard"}
"""
from conftest import api_headers
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient

import backend.main as main_mod


def _fresh_metrics():
    from backend.metrics import reset_for_test
    reset_for_test()




def test_metrics_counters():
    _fresh_metrics()
    from backend.metrics import (
        count_budget_exceed, count_budget_warn, count_disconnect,
        count_event, count_guard, count_mode, record_llm, snapshot,
    )
    count_event("done")
    count_event("done")
    count_event("token")  
    count_mode("plan")
    count_mode("collab")
    count_guard("repeat_guard")
    count_guard("depth_reject")
    count_budget_warn()
    count_budget_exceed()
    count_disconnect()
    record_llm({"prompt_tokens": 1000, "completion_tokens": 500}, elapsed_ms=1200)

    s = snapshot()
    assert s["events"]["done"] == 2
    assert "token" not in s["events"], "高频内容流不计（防膨胀）"
    assert s["modes"] == {"plan": 1, "collab": 1}
    assert s["guards"] == {"repeat_guard": 1, "depth_reject": 1}
    assert s["budget_warns"] == 1 and s["budget_exceeds"] == 1
    assert s["disconnects"] == 1
    assert s["llm_calls"] == 1
    assert s["prompt_tokens"] == 1000 and s["completion_tokens"] == 500
    assert s["cost_yuan"] > 0
    assert s["llm_elapsed_ms"] == 1200.0




def test_metrics_render_prometheus():
    _fresh_metrics()
    from backend.metrics import count_event, count_guard, count_mode, render_metrics
    count_event("done")
    count_mode("explore")
    count_guard("token_fuse")

    text = render_metrics()
    assert "# HELP dc_events_total" in text
    assert "# TYPE dc_events_total counter" in text
    assert 'dc_event_total{type="done"} 1' in text
    assert 'dc_mode_total{mode="explore"} 1' in text
    assert 'dc_guard_reject_total{reason="token_fuse"} 1' in text
    assert "dc_uptime_seconds" in text
    assert "dc_cost_yuan_total" in text




def test_api_metrics_endpoint(monkeypatch):
    _fresh_metrics()
    tmp = tempfile.mkdtemp(prefix="dc_i17_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager
    main_mod.memory = MemoryManager(data_dir=tmp)
    main_mod.store = None

    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get("/api/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers.get("content-type", "")
    assert "dc_uptime_seconds" in r.text

    rj = client.get("/api/metrics?format=json")
    data = rj.json()
    assert "events" in data and "modes" in data and "guards" in data
    assert "llm_calls" in data and "cost_yuan" in data




def test_emit_metrics_wiring():
    _fresh_metrics()
    import asyncio
    from backend.metrics import snapshot
    from backend.orchestration.emit import emit

    class _Ws:
        def __init__(self):
            self.sent = []

        async def send_json(self, p):
            self.sent.append(p)

    ws = _Ws()
    asyncio.run(emit(ws, {"type": "mode_decided", "mode": "solo", "conversation_id": "c1"}))
    asyncio.run(emit(ws, {"type": "done", "conversation_id": "c1"}))
    asyncio.run(emit(ws, {"type": "token", "conversation_id": "c1", "delta": "x"}))

    s = snapshot()
    assert s["events"]["mode_decided"] == 1
    assert s["events"]["done"] == 1
    assert "token" not in s["events"], "高频流不计"
    assert s["modes"]["solo"] == 1




def test_guard_metrics_wiring_repeat_guard():
    """空转守卫命中 → metrics dc_guard_reject_total{reason=repeat_guard} +1。"""
    _fresh_metrics()
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    _CFG = {
        "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25},
        "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
        "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
    }

    class _RepeatLLM:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            import json as _json
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            n_tool = sum(1 for m in messages if m.get("role") == "tool")
            if n_tool >= 4:
                yield ("text", "（收尾）")
            else:
                yield ("text", "")
                yield ("tool_calls", [{
                    "id": f"tc-r{n_tool}",
                    "function": {"name": "grep",
                                 "arguments": _json.dumps({"pattern": "foo", "path": "."})},
                }])
            yield ("usage", usage)

    class _Ws:
        def __init__(self):
            self.sent = []

        async def send_json(self, p):
            self.sent.append(p)

        async def receive_json(self):
            import asyncio
            await asyncio.Event().wait()

    tmp = tempfile.mkdtemp(prefix="dc_i17_guard_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", "搜索 foo", msg_type="normal", source="direct", speaker="user")
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_RepeatLLM(), config=_CFG,
                     conv_id=conv_id, user_message="搜索 foo", workspace=tmp)
    import asyncio
    for _ in range(5):
        asyncio.run(step(state, ctx, st))
        if state.abort_reason or state.gate:
            break
        if any(e.get("type") == "done" for e in ws.sent):
            break

    from backend.metrics import snapshot
    assert snapshot()["guards"].get("repeat_guard", 0) >= 1, "空转守卫命中应计入 metrics"
