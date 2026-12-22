# -*- coding: utf-8 -*-
"""v3.36（2026-08-10 事故修复）：断线中断恢复与假死态 stop 复位。

背景：WS 断线导致 turn 无收尾（chat_fsm except 只记日志），前端 running 永不复位
（done/pipeline_abort 是唯一复位源）→ 停止按钮失效。三层修复：
1. run_role_turn 断线不再 re-raise → 返回收尾（_finish_turn 落 turn_done/消息）；
2. chat_fsm finally 兜底：残留态置 abort_reason=disconnect（仅无 gate/abort 时）；
3. main.py stop 分支：假死残留态点停止 → 置 abort_reason=user + 推 pipeline_abort。
"""
import asyncio
import json
import os
import sys
import tempfile
import time

import pytest

from conftest import _CFG

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _mk_env():
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_disconn_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    conv = mm.create_conversation()
    return mm, st, conv["id"]



def test_zombie_stop_resets(monkeypatch):
    from backend.main import chat_fsm
    from backend.orchestration.state import PipelineState

    mm, st, conv_id = _mk_env()
    
    st.save(PipelineState(conv_id=conv_id, started_at=int(time.time())))

    class Ws:
        def __init__(self):
            self.sent = []
            self._msgs = [{"type": "stop", "conversation_id": conv_id}]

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

    import backend.main as main_mod
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "load_config", lambda: json.loads(json.dumps(_CFG)))

    ws = Ws()
    asyncio.run(chat_fsm(ws))

    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert aborts, "假死态 stop 应回推 pipeline_abort"
    assert aborts[0].get("abort_reason") == "user"
    loaded = st.load(conv_id)
    assert loaded.abort_reason == "user", "abort_reason 应落库"
    assert loaded.stop_requested is True, "stop_requested 应落库"



def test_disconnect_mid_stream_finishes_turn(monkeypatch):
    from backend.main import chat_fsm
    from backend.orchestration.state import PipelineState

    mm, st, conv_id = _mk_env()
    st.save(PipelineState(conv_id=conv_id, started_at=int(time.time())))

    class Llm:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            yield ("reasoning_start", None)
            yield ("reasoning", "thinking...")
            yield ("content", "结论")
            yield ("text", "结论")
            yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})

    class Ws:
        """send_json 第 4 次调用起抛断线（start=1，场景/意图事件若干，流式期间断）。"""

        def __init__(self, conv_id):
            self.sent = []
            self._send_count = 0
            self._msgs = [{"type": "chat", "conversation_id": conv_id, "content": "你好"}]

        async def accept(self):
            pass

        async def receive_json(self):
            if self._msgs:
                return self._msgs.pop(0)
            from starlette.websockets import WebSocketDisconnect
            raise WebSocketDisconnect()

        async def send_json(self, payload):
            
            if payload.get("type") in ("reasoning", "token"):
                from starlette.websockets import WebSocketDisconnect
                raise WebSocketDisconnect("test disconnect")
            self.sent.append(payload)

        async def close(self):
            pass

    import backend.main as main_mod
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", Llm())
    monkeypatch.setattr(main_mod, "load_config", lambda: json.loads(json.dumps(_CFG)))

    ws = Ws(conv_id)
    asyncio.run(chat_fsm(ws))

    loaded = st.load(conv_id)
    
    
    assert loaded.abort_reason is None, "断线不应触发 abort"



def test_disconnect_before_turn_fallback_abort(monkeypatch):
    from backend.main import chat_fsm
    from backend.orchestration.state import PipelineState

    mm, st, conv_id = _mk_env()
    st.save(PipelineState(conv_id=conv_id, started_at=int(time.time())))

    class Llm:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            yield ("text", "ok")
            yield ("usage", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    class Ws:
        def __init__(self, conv_id):
            self.sent = []
            self._msgs = [{"type": "chat", "conversation_id": conv_id, "content": "你好"}]

        async def accept(self):
            pass

        async def receive_json(self):
            if self._msgs:
                return self._msgs.pop(0)
            from starlette.websockets import WebSocketDisconnect
            raise WebSocketDisconnect()

        async def send_json(self, payload):
            
            from starlette.websockets import WebSocketDisconnect
            raise WebSocketDisconnect("test disconnect")

        async def close(self):
            pass

    import backend.main as main_mod
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", Llm())
    monkeypatch.setattr(main_mod, "load_config", lambda: json.loads(json.dumps(_CFG)))

    ws = Ws(conv_id)
    asyncio.run(chat_fsm(ws))

    loaded = st.load(conv_id)
    assert loaded.turn_done is False
    assert loaded.abort_reason == "disconnect", "turn 开始前断线 → finally 兜底置 disconnect"
