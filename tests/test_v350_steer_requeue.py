# -*- coding: utf-8 -*-
"""v3.50：空闲 steer/steer_interrupt → 后端回推 steer_requeue（不执行）。

排队/立即引导在**无进行中 turn**（空闲）时到达后端：不再转 chat 执行（与前端
done→flushPendingSteers 转 chat 存在收尾窗口双发竞态），统一回推 steer_requeue
（带 content + id），由前端把对应待定条目作为新对话 chat 消息发送；条目不在
（已由 done flush 处理）→ 前端忽略，天然去重。空 content 直接忽略。

单测纯机械 / fake LLM，0 真实 API 调用。
"""
import asyncio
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
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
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


class _QuietLLM:
    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("text", "已完成")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _drive(monkeypatch, msgs):
    import backend.main as main_mod
    from backend.main import chat_fsm
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_v350_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _QuietLLM())
    monkeypatch.setattr(main_mod, "load_config", lambda: _CFG)

    ws = _Ws(msgs)
    asyncio.run(chat_fsm(ws))
    return ws, st, tmp


def test_idle_steer_requeued_not_executed(monkeypatch):
    """空闲 steer → 回推 steer_requeue（带 content + id），不转 chat 执行。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "steer", "conversation_id": "conv-idle-1", "content": "改用本地", "id": "steer-1"},
    ])
    reqs = [e for e in ws.sent if e.get("type") == "steer_requeue"]
    assert reqs, "空闲 steer 应回推 steer_requeue"
    assert reqs[0].get("content") == "改用本地", f"应带引导内容，实际 {reqs[0]}"
    assert reqs[0].get("id") == "steer-1", f"应带条目 id（前端精确匹配），实际 {reqs[0]}"
    assert reqs[0].get("conversation_id") == "conv-idle-1"
    
    assert not any(e.get("type") == "start" for e in ws.sent), "空闲 steer 不应触发新 turn"


def test_idle_steer_interrupt_requeued(monkeypatch):
    """空闲 steer_interrupt → 同样回推 steer_requeue（立即模式空闲 = 本轮已结束）。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "steer_interrupt", "conversation_id": "conv-idle-2", "content": "立即改", "id": "steer-2"},
    ])
    reqs = [e for e in ws.sent if e.get("type") == "steer_requeue"]
    assert reqs, "空闲 steer_interrupt 应回推 steer_requeue（此前静默吞掉）"
    assert reqs[0].get("content") == "立即改"
    assert reqs[0].get("id") == "steer-2"
    assert not any(e.get("type") == "start" for e in ws.sent), "不应触发新 turn（由前端执行）"


def test_idle_steer_empty_content_ignored(monkeypatch):
    """空 content 引导 → 直接忽略（不推 requeue、不崩溃）。"""
    ws, st, tmp = _drive(monkeypatch, [
        {"type": "steer", "conversation_id": "conv-idle-3", "content": "  "},
        {"type": "steer_interrupt"},
    ])
    assert not any(e.get("type") == "steer_requeue" for e in ws.sent), "空内容不应回推 requeue"
    assert isinstance(ws.sent, list), "主循环正常退出"
