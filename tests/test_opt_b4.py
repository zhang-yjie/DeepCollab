"""M-opt B4：经济性补漏（P2）测试 —— 中期验收质量优化.md §3 批次 B4。

验收点：
- set_budget ws 入口：写库（原子 UPDATE）+ 幂等 + 非法值拒绝（非数字/负数/NaN/Inf）
- 预算超限（2026-08 起 = 纯提醒）：cost_total >= cost_budget → fsm.step 发 cost_warning(critical) 一次，不置 gate、不熔断
- 会话默认预算：新会话应用 config.budget.default_cost_budget
- 单次输入熔断（v3.70 起）：见 tests/test_v370_llm_fuse.py（原 guards.max_tool_input_tokens 已退役）
- set_budget 与 chat 主循环同源竞态处置：B1 per-conv 锁 + update_field 白名单

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile
import time

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "upgrade_to_collab_ctx_chars": 20000,
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
        "subtask_timeout_s": 60,
        "subtask_max_tool_iters": 15,
        "max_test_loop": 3,
        "review_max_count": 1,
        "max_tool_input_tokens": 500000,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st


def _install_store(monkeypatch, st):
    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "store", st)


def _seed_conv(st, conv_id="c1"):
    from backend.orchestration.state import PipelineState

    st.save(PipelineState(conv_id=conv_id, started_at=int(time.time())))
    return conv_id




def test_set_budget_valid_idempotent(monkeypatch):
    from backend.main import _handle_set_budget

    tmp = tempfile.mkdtemp(prefix="dc_b4_set_")
    mm, st = _make_env(tmp)
    _seed_conv(st)
    _install_store(monkeypatch, st)
    ws = FakeWs()

    asyncio.run(_handle_set_budget(ws, "c1", 5.0))
    assert st.load("c1").cost_budget == 5.0
    types = [e.get("type") for e in ws.sent]
    assert "budget_set" in types
    assert next(e for e in ws.sent if e.get("type") == "budget_set")["cost_budget"] == 5.0

    
    ws.sent.clear()
    asyncio.run(_handle_set_budget(ws, "c1", 5.0))
    assert st.load("c1").cost_budget == 5.0
    assert any(e.get("type") == "budget_set" for e in ws.sent)

    
    ws.sent.clear()
    asyncio.run(_handle_set_budget(ws, "c1", None))
    assert st.load("c1").cost_budget is None


def test_set_budget_invalid_rejected(monkeypatch):
    from backend.main import _handle_set_budget

    tmp = tempfile.mkdtemp(prefix="dc_b4_invalid_")
    mm, st = _make_env(tmp)
    _seed_conv(st)
    _install_store(monkeypatch, st)
    ws = FakeWs()

    for bad in ("abc", -1, float("nan"), float("inf")):
        ws.sent.clear()
        asyncio.run(_handle_set_budget(ws, "c1", bad))
        assert any(e.get("type") == "error" for e in ws.sent), f"{bad!r} 应被拒绝"
        assert not any(e.get("type") == "budget_set" for e in ws.sent)
    
    assert st.load("c1").cost_budget is None

    
    ws.sent.clear()
    asyncio.run(_handle_set_budget(ws, "no-such-conv", 5.0))
    assert any(e.get("type") == "error" for e in ws.sent)




def test_budget_exceeded_only_warns_no_gate(monkeypatch):
    """超预算 → cost_warning(critical) 提醒一次；不置 gate、不 abort、不挂起（旧行为已移除）。"""
    from backend.main import _handle_set_budget
    from backend.orchestration.fsm import step, FsmContext
    from backend.orchestration.state import PipelineState

    async def _stub_solo(state, ctx, store):
        return state  

    monkeypatch.setattr("backend.orchestration.fsm._run_flow_entry", _stub_solo)

    tmp = tempfile.mkdtemp(prefix="dc_b4_abort_")
    mm, st = _make_env(tmp)
    _seed_conv(st)
    _install_store(monkeypatch, st)
    ws = FakeWs()

    asyncio.run(_handle_set_budget(ws, "c1", 5.0))

    
    state = st.load("c1")
    state.cost_total = 5.0
    st.save(state)

    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=None, config=_CFG,
                     conv_id="c1", workspace=tmp)
    asyncio.run(step(state, ctx, st))

    
    assert state.abort_reason is None
    assert state.gate is None
    assert state.confirm_kind != "budget"
    warn_ev = next(e for e in ws.sent if e.get("type") == "cost_warning")
    assert warn_ev["level"] == "critical"
    assert warn_ev["cost_total"] == 5.0
    assert (state.anchor_stats or {}).get("budget_exceed_sent") is True, "提醒应节流一次"




def test_new_conv_applies_default_budget(monkeypatch):
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_b4_default_")
    mm, st = _make_env(tmp)

    class _LLM:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            usage = {"prompt_tokens": 5, "completion_tokens": 5, "total_tokens": 10}
            yield ("text", "完成。")
            yield ("usage", usage)

    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _LLM())
    
    cfg = dict(_CFG)
    cfg["budget"] = {"default_cost_budget": 10.0}
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)

    class _Ws:
        def __init__(self):
            self.sent = []
            self._msgs = [{"type": "chat", "conversation_id": "new-conv", "content": "你好"}]

        async def accept(self):
            pass

        async def receive_json(self):
            if self._msgs:
                return self._msgs.pop(0)
            from starlette.websockets import WebSocketDisconnect
            raise WebSocketDisconnect()

        async def send_json(self, payload):
            self.sent.append(payload)

        async def close(self):
            pass

    ws = _Ws()
    asyncio.run(chat_fsm(ws))

    state = st.load("new-conv")
    assert state is not None
    assert state.cost_budget == 10.0





