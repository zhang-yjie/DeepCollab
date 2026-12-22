# -*- coding: utf-8 -*-
"""场景仅手动（v3.41+ 无自动识别/无自动切换）回归用例。

覆盖：
1. switch_scene 不再有 auto 参数（自动路径已退役，防回归）
2. chat_fsm 端到端：即使消息命中 scene_router 规则（配置仍保留兼容），
   场景也不会被自动识别/自动切换——不推 scene_updated、绑定与 skill 不变

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import inspect
import os
import sys
import tempfile

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "max_repeat_tool_calls": 3,
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
        "subtask_timeout_s": 60,
        "max_test_loop": 3,
        "review_max_count": 1,
        "max_tool_input_tokens": 500000,
    },
    "checkpoint": {"enabled": False},
    "context": {"reset_fold_turns": 3, "reset_fold_keep_recent": 2, "compress_turns": 100},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [
        {"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}
    ],
    "scene_router": {
        "enabled": True,
        "rules": [
            {"name": "软件开发", "keywords": ["代码", "编程", "开发", "实现", "接口", ".py"], "expertise": ["programming"], "skill": "requirement-analysis"},
            {"name": "文学创作", "keywords": ["写一篇", "小说", "散文"], "expertise": ["writing"], "skill": "writing"},
            {"name": "文档整理", "keywords": ["整理", "汇总"], "expertise": ["office"], "skill": "q-and-a"},
        ],
        "default_expertise": ["encyclopedia"],
        "default_skill": "q-and-a",
        "fallback_llm": {"enabled": False},
    },
}


class _FakeLLM:
    """solo 模式 fake：任何调用立即返回文本 + usage（0 真实 API）。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "已完成：任务已完成。")
        yield ("usage", usage)


class _E2EWs:
    """逐轮驱动型 ws：队列只有本轮消息；队列空挂起，测试检测到 done 后 release 退出。"""

    def __init__(self, msgs):
        self._msgs = list(msgs)
        self._done = asyncio.Event()
        self.sent = []

    async def accept(self):
        pass

    async def receive_json(self):
        if self._msgs:
            return self._msgs.pop(0)
        await self._done.wait()
        from starlette.websockets import WebSocketDisconnect
        raise WebSocketDisconnect()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        self._done.set()

    def release(self):
        self._done.set()

    def events(self, etype):
        return [e for e in self.sent if e.get("type") == etype]


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st


def _install(monkeypatch, mm, st, llm, cfg):
    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", llm)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)


async def _drive_round(ws, timeout_s=15.0):
    """驱动 chat_fsm 处理 ws 队列中的本轮消息，直到一轮结束。"""
    import backend.main as main_mod

    task = asyncio.create_task(main_mod.chat_fsm(ws))
    deadline = asyncio.get_running_loop().time() + timeout_s
    while True:
        types = {e.get("type") for e in ws.sent}
        if types & {"done", "error", "pipeline_abort", "assistant_message"}:
            break
        if task.done():
            break
        if asyncio.get_running_loop().time() > deadline:
            ws.release()
            await task
            raise AssertionError(f"chat_fsm 超时未完成，已发事件: {[e.get('type') for e in ws.sent]}")
        await asyncio.sleep(0.01)
    ws.release()
    await asyncio.wait_for(task, 10)


def _confirm_until_done(mm, st, conv_id, max_rounds=6):
    """gate 挂起时循环补「确认」直到 done。"""
    for _ in range(max_rounds):
        state = st.load(conv_id)
        if state.gate is None or state.turn_done:
            return
        ws = _E2EWs([{"type": "chat", "conversation_id": conv_id, "content": "确认"}])
        asyncio.run(_drive_round(ws))
    raise AssertionError(f"确认链未收敛（{max_rounds} 轮后仍有 gate）")




def test_switch_scene_no_auto_param(tmp_path):
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=str(tmp_path))
    conv = mm.create_conversation()
    conv_id = conv["id"]

    sig = inspect.signature(mm.switch_scene)
    assert "auto" not in sig.parameters, "switch_scene 不应再有 auto 参数（自动切换已退役）"

    
    mm.set_expertise(conv_id, ["软件开发"])
    r1 = asyncio.run(mm.switch_scene(conv_id, "文学创作"))
    r2 = asyncio.run(mm.switch_scene(conv_id, "软件开发"))
    assert r1["switched"] is True and r2["switched"] is True
    assert r1["reason"] == "manual" and r2["reason"] == "manual"




def test_chat_fsm_does_not_auto_switch_scene(monkeypatch):
    tmp = tempfile.mkdtemp(prefix="dc_scene_manual_")
    mm, st = _make_env(tmp)
    _install(monkeypatch, mm, st, _FakeLLM(), _CFG)
    conv_id = "conv-manual-1"

    
    mm.ensure_conversation(conv_id)
    mm.set_expertise(conv_id, ["programming"])
    mm.set_skill(conv_id, "requirement-analysis")

    
    ws = _E2EWs([{"type": "chat", "conversation_id": conv_id, "content": "帮我写一篇科幻小说"}])
    asyncio.run(_drive_round(ws))
    _confirm_until_done(mm, st, conv_id)

    assert not ws.events("scene_updated"), "命中规则消息不应触发自动切换（scene_updated）"
    assert not any("已自动切换" in (e.get("message") or "") for e in ws.sent), "不应推自动切换 busy 提示"
    assert mm.get_expertise(conv_id) == ["programming"], "绑定应保持用户手动选择的编程"
    assert mm.get_skill(conv_id) == "requirement-analysis", "skill 应保持手动绑定"
