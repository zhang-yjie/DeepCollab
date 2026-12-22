# -*- coding: utf-8 -*-
"""v3.91 子任务终态事件一致性：面板状态与 ToolResult 对齐。

用户规则：只要子任务最后返回了输出结果就算成功，中间命令/工具报错不影响
最终状态判定。覆盖：
1. 正常完成 → subtask_done
2. 预算耗尽 + 收尾报 running + 已有部分输出 → 补发 subtask_done（此前卡「运行中」）
3. 预算耗尽 + 收尾报 running + 无输出 → 兜底补发 subtask_error（终态，不再永久运行中）
4. 预算耗尽 + 收尾报 completed → subtask_done（回归）

单测纯机械 / FakeLLM，0 真实 LLM 调用。
"""

import asyncio
import json
import os
import sys
import tempfile

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "permission_mode": "ask",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300, "subtask_resume_max": 5},
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:
    """子会话 LLM：首次返回 file_read 工具调用（或正文），后续返回收尾 JSON 契约。"""

    def __init__(self, delay: float = 0, final_status: str = "completed",
                 first_content: str = ""):
        self.calls = 0
        self.delay = delay
        self.final_status = final_status
        self.first_content = first_content

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            if self.first_content:
                yield ("content", self.first_content)
            yield ("tool_calls", [{
                "id": "call_1", "type": "function",
                "function": {"name": "file_read", "arguments": "{\"path\": \"not_exist.txt\"}"},
            }])
            yield ("usage", usage)
        else:
            if self.final_status == "completed":
                yield ("text", '{"status": "completed", "result": "完工结论"}')
            else:
                yield ("text", '{"status": "running", "progress": "已读3个文件", '
                               '"reason": "需要更多时间", "estimate_s": 120}')
            yield ("usage", usage)


class FakeLLMPlain:
    """正常完成：首次直接输出正文，无工具调用。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "任务结果摘要")
        yield ("usage", usage)


def _env(cfg=None, llm=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_status_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm or FakeLLM(final_status="completed"),
        memory=mm, config=cfg or json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws


def _event_types(ws):
    return [p.get("type") for p in ws.sent]


def test_normal_completion_emits_done():
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(llm=FakeLLMPlain())
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))
    assert r.success
    types = _event_types(ws)
    assert types[-1] == "subtask_done"
    done = [p for p in ws.sent if p.get("type") == "subtask_done"][0]
    assert done["task_id"] == r.data["task_id"]
    assert "任务结果摘要" in done["result_summary"]


def test_budget_running_with_output_emits_done():
    """预算耗尽 + 收尾报 running + 已有部分输出：面板收到 subtask_done，不再卡运行中。"""
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(llm=FakeLLM(delay=0.05, final_status="running", first_content="部分进展"))
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务", timeout_s=0.02))
    assert not r.success
    assert r.data["status"] == "extension_request"
    types = _event_types(ws)
    assert "subtask_done" in types
    done = [p for p in ws.sent if p.get("type") == "subtask_done"][0]
    assert "部分进展" in done["result_summary"]
    assert types[-1] == "subtask_done"


def test_budget_running_without_output_emits_error():
    """预算耗尽 + 收尾报 running + 无输出：兜底补发 subtask_error，结束非「运行中」。"""
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(llm=FakeLLM(delay=0.05, final_status="running", first_content=""))
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务", timeout_s=0.02))
    assert not r.success
    assert r.data["status"] == "extension_request"
    types = _event_types(ws)
    assert "subtask_error" in types
    assert "subtask_done" not in types
    assert types[-1] == "subtask_error"
    err = [p for p in ws.sent if p.get("type") == "subtask_error"][0]
    assert err["task_id"] == r.data["task_id"]


def test_budget_completed_emits_done():
    """预算耗尽 + 收尾报 completed：正常完成路径，subtask_done 回归。"""
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(llm=FakeLLM(delay=0.05, final_status="completed", first_content="部分进展"))
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务", timeout_s=0.02))
    assert r.success
    types = _event_types(ws)
    assert types[-1] == "subtask_done"
    done = [p for p in ws.sent if p.get("type") == "subtask_done"][0]
    assert "完工结论" in done["result_summary"]


def test_cancel_with_output_emits_done():
    """用户停止但已有输出：视为返回了结果 → subtask_done（回归锁定）。"""
    from backend.core.context import cancel_event_var
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env(llm=FakeLLM(final_status="completed"))
    ev = asyncio.Event()
    ev.set()
    tok = cancel_event_var.set(ev)
    try:
        r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))
    finally:
        cancel_event_var.reset(tok)
    assert r.success  # 已返回输出（含停止注记）→ 按用户规则视为成功
    types = _event_types(ws)
    assert types[-1] == "subtask_done"
