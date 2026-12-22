# -*- coding: utf-8 -*-
"""v3.86（交付模式退役）：confirm_mode 只保留 regular 的验证用例。

用户拍板：去掉聊天输入框的常规/交付切换，代码不再区分确认模式。
delivery 分支（跳铁律确认、裁剪确认提示）已全部删除，regular 行为不变：
- 权限档位收敛为 plan/yolo（用户拍板）：不再有「询问」档，首次写操作不落确认 gate；
- 主对话引导词不含 request_confirm 提示（v3.77 弹框机制移除后恒不注入）。
"""
import asyncio
import json
import os
import sys
import tempfile
import time

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "permission_mode": "ask",  
    
    "cognitive_hints": (
        "## 认知启发（遇到时自主选用，非流程强加）\n"
        "- **execute（执行）**：按计划/需求逐步执行；"
        "写操作前系统会按操作危险度确认；每步完成后简要记录结果。\n"
    ),
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "upgrade_to_collab_ctx_chars": 20000,
        "max_tool_iters": 25,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test",
                   "base_url": "https://api.deepseek.com/v1",
                   "api_format": "chat_completions"}],
}


class WriteLLM:
    """首轮直接调 apply_patch（Add File）；第二轮文本收尾。捕获 system 文本供引导词断言。"""

    def __init__(self):
        self.sys_texts = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None,
                                     **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        self.sys_texts = [m.get("content") or ""
                          for m in messages if m.get("role") == "system"]
        has_tool = any(m.get("role") == "tool" for m in messages)
        if not has_tool:
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "tc-w",
                "function": {"name": "apply_patch",
                             "arguments": json.dumps({"patch": "*** Begin Patch\n*** Add File: out.md\n+hello\n*** End Patch"})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "写完了。")
            yield ("usage", usage)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _run_turn(tmp, msg, llm):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct",
                   speaker="user")
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    if not state.gate:
        state.reset_for_new_turn()
    cfg = dict(_CFG)
    cfg["permission_mode"] = "yolo"
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                     conv_id=conv_id, user_message=msg, workspace=tmp)
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, llm


def test_regular_no_longer_confirms_first_write():
    """两档模式（plan/yolo）下不再有首次写确认：yolo 档写操作直接落地。"""
    tmp = tempfile.mkdtemp(prefix="dc_cm_regular_")
    llm = WriteLLM()
    state, sent, llm = _run_turn(tmp, "写一份 out.md", llm)
    from backend.orchestration.state import Gate
    assert state.gate != Gate.WAIT_CONFIRM, \
        f"两档模式下不应落首次写确认 gate，实际 gate={state.gate}"
    confirms = [e for e in sent if e.get("type") == "assistant_message"
                and "操作确认" in (e.get("content") or "")]
    assert not confirms, "两档模式下不应弹出操作确认"
    
    assert os.path.exists(os.path.join(tmp, "out.md")), "yolo 档下写操作应直接落地"


def test_regular_guidance_omits_confirm():
    """regular：引导词不含 request_confirm 提示（v3.77 弹框机制移除后恒不注入）。"""
    tmp = tempfile.mkdtemp(prefix="dc_cm_guide_r_")
    llm = WriteLLM()
    state, sent, llm = _run_turn(tmp, "写一份 out.md", llm)
    joined = "\n".join(llm.sys_texts)
    assert "request_confirm" not in joined, "regular 引导词不应提 request_confirm"
