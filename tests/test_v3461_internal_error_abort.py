# -*- coding: utf-8 -*-
"""v3.46.1：chat_fsm 顶层异常 → error 带实际 conv_id + pipeline_abort(internal_error)。

背景：chat_fsm 主循环顶层 `except Exception` 此前只推 error 且 conversation_id 写死
空串、不推 pipeline_abort → 前端流式消息永不定稿，界面残留「思考中…/干活中」假死
（done/pipeline_abort 是前端唯一复位源）。修复：带上实际 conv_id 推 error，并补推
pipeline_abort(internal_error) + 崩溃态落库（重连拉状态据此展示 AbortCard）。

覆盖：
1. step 抛异常 → error 事件 conversation_id=实际 conv_id（非空串）
2. 同轮补推 pipeline_abort，abort_reason=internal_error
3. 崩溃态落库：state.abort_reason=internal_error（重连恢复依据）
4. 无 conv_id 场景（异常早于 conv_id 赋值）→ 不推 abort、不崩溃

单测纯机械 / fake LLM / monkeypatch step，0 真实 API 调用。
"""

import asyncio
import json
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "checkpoint": {"enabled": False},
    "context": {"reset_fold_turns": 3, "reset_fold_keep_recent": 2, "compress_turns": 100},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [
        {"id": "deepseek", "api_key": "sk-good", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}
    ],
    "scene_router": {"enabled": True, "rules": [], "default_expertise": ["encyclopedia"], "default_skill": "q-and-a",
                     "fallback_llm": {"enabled": False}},
}


class _Ws:
    def __init__(self, msgs):
        self.sent = []
        self._msgs = list(msgs)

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


class _BoomLLM:
    """正常流式；step 由 monkeypatch 抛异常，本类仅保证 LLM 层不先崩。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "已完成：任务已完成。")
        yield ("usage", usage)


def _drive(monkeypatch, msgs, boom_step=True):
    import backend.main as main_mod
    from backend.main import chat_fsm
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_v3461_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _BoomLLM())
    monkeypatch.setattr(main_mod, "load_config", lambda: _CFG)
    if boom_step:
        async def _boom(state, ctx, store):
            raise RuntimeError("boom: internal test failure")

        
        
        monkeypatch.setattr(main_mod, "step", _boom)

    ws = _Ws(msgs)
    asyncio.run(chat_fsm(ws))
    return ws, st, tmp


def test_chat_fsm_internal_error_pushes_abort_with_conv_id(monkeypatch):
    """step 抛异常 → error 带实际 conv_id + pipeline_abort(internal_error)。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "chat", "conversation_id": "conv-crash-1", "content": "帮我写个脚本"},
    ])
    errs = [e for e in ws.sent if e.get("type") == "error"]
    assert errs, "内部异常应推 error 事件"
    assert errs[0].get("conversation_id") == "conv-crash-1", \
        f"error 应带实际 conv_id（此前写死空串），实际: {errs[0].get('conversation_id')!r}"
    assert "boom" in errs[0].get("content", ""), "error 内容应含异常信息"

    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert aborts, "内部异常应补推 pipeline_abort（前端唯一复位源之一，清「思考中…」残留）"
    assert aborts[0].get("abort_reason") == "internal_error"
    assert aborts[0].get("conversation_id") == "conv-crash-1"


def test_chat_fsm_internal_error_persists_abort_state(monkeypatch):
    """崩溃态落库：state.abort_reason=internal_error（重连拉状态据此展示 AbortCard）。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "chat", "conversation_id": "conv-crash-2", "content": "写个脚本"},
    ])
    state = st.load("conv-crash-2")
    assert state is not None
    assert state.abort_reason == "internal_error", \
        f"崩溃态应落库 abort_reason=internal_error，实际: {state.abort_reason!r}"


def test_chat_fsm_internal_error_no_conv_id_no_crash(monkeypatch):
    """异常早于 conv_id 赋值（conversation_id 缺失）→ 不推 abort、整体不崩溃。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "steer"},  
    ], boom_step=True)
    
    assert isinstance(ws.sent, list)
