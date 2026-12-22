# -*- coding: utf-8 -*-
"""v3.72 流式泄漏标签分片用例（2026-08-15 修复：前端闪现残缺 <tool_calls>）。

事故：<tool_calls> 标签逐 delta 流式到达（如 "<tool_c" 先到、"alls>..." 后到），
v3.53 截断只匹配完整标签 → 残缺前缀先被推送到前端（实测用户可见 "<tool_c"）。
v3.72 修复：content delta 先悬停（不推送），下一 delta 到达后用完整 content_acc
判定——命中泄漏则连悬停一起丢弃（前端零闪现）；未命中才补推悬停；流结束
flush 悬停防丢尾段。
本文件覆盖：
1. 泄漏标签分片 → 前端 token 消息不含任何 XML 残渣；
2. 正常文本分片 → 全部 delta 到达（悬停 flush 不丢尾段）；
3. 完整单 delta 泄漏 → 与 v3.53 一致截断。
"""
import asyncio
import os
import sys
import tempfile

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "guards": {"max_tool_iters": 5, "max_tool_input_tokens": 500000},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


class _SlicedLeakLLM:
    """泄漏 XML 分多个 content delta 到达（<tool_c 与 alls> 不同 chunk）。"""

    def __init__(self, slices, calls_before_normal=1):
        self.slices = slices
        self.calls = 0
        self.calls_before_normal = calls_before_normal

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls <= self.calls_before_normal:
            for s in self.slices:
                yield ("content", s)
            yield ("usage", usage)
        else:
            yield ("content", "收尾正文")
            yield ("usage", usage)


class _NormalLLM:
    """正常文本分片（悬停 flush 防丢尾段验证）。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        for s in ["你好，", "这是", "正常正文", "。"]:
            yield ("content", s)
        yield ("usage", usage)


async def _run(conv_id, llm, tmp, tools=None):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext, build_role_context
    from backend.orchestration.state import PipelineState
    from backend.orchestration.role_runner import ToolProtocolError, run_role_turn

    mm = MemoryManager(data_dir=str(tmp))
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id=conv_id, user_message="hi", workspace=str(tmp),
    )
    state = PipelineState(conv_id=conv_id)
    rc = build_role_context("main", ctx, effort="high")
    try:
        result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], tools or [])
    except ToolProtocolError as e:
        result = e
    return ws, result


@pytest.mark.asyncio
async def test_sliced_leak_prefix_not_pushed(tmp_path):
    """泄漏标签分片（<tool_c 与 alls> 分属两个 delta）→ 前端 token 不含 XML 残渣。"""
    leak = (
        "先检查一下。\n<tool_calls>\n"
        '<invoke name="file_read">\n<parameter name="path" string="true">x.py</parameter>\n'
        "</invoke>\n</tool_calls>"
    )
    split = 6  
    slices = [leak[:split], leak[split:split + 8], leak[split + 8:]]
    llm = _SlicedLeakLLM(slices)
    ws, result = await _run("c-sliced", llm, tmp_path)
    tokens = "".join(e.get("delta", "") for e in ws.sent if e.get("type") == "token")
    assert "tool_calls" not in tokens, f"前端不应出现 XML 残渣，实际: {tokens!r}"
    assert "invoke" not in tokens, f"前端不应出现 XML 残渣，实际: {tokens!r}"
    assert tokens.strip() == "先检查一下。", f"只应保留 XML 前的正文，实际: {tokens!r}"
    from backend.orchestration.role_runner import ToolProtocolError
    assert isinstance(result, ToolProtocolError), "无工具轮 XML 泄漏应协议失败（fail-closed）"


@pytest.mark.asyncio
async def test_single_delta_leak_still_truncated(tmp_path):
    """完整单 delta 泄漏 → v3.53 行为保持：截断 XML，只推前缀正文。"""
    leak = (
        "结论如下。\n<tool_calls>\n"
        '<invoke name="file_read">\n<parameter name="path" string="true">x.py</parameter>\n'
        "</invoke>\n</tool_calls>"
    )
    llm = _SlicedLeakLLM([leak])
    ws, result = await _run("c-single", llm, tmp_path)
    tokens = "".join(e.get("delta", "") for e in ws.sent if e.get("type") == "token")
    assert "tool_calls" not in tokens
    assert tokens.strip() == "结论如下。", f"实际: {tokens!r}"
    from backend.orchestration.role_runner import ToolProtocolError
    assert isinstance(result, ToolProtocolError), "无工具轮 XML 泄漏应协议失败（fail-closed）"


@pytest.mark.asyncio
async def test_normal_text_all_deltas_flushed(tmp_path):
    """正常文本分片 → 悬停 flush 不丢尾段（含流结束前最后一个 delta）。"""
    llm = _NormalLLM()
    ws, result = await _run("c-normal", llm, tmp_path)
    tokens = "".join(e.get("delta", "") for e in ws.sent if e.get("type") == "token")
    assert tokens == "你好，这是正常正文。", f"正常文本不应丢失，实际: {tokens!r}"
    from backend.orchestration.role_runner import ToolProtocolError
    assert not isinstance(result, ToolProtocolError), "正常文本不应触发协议失败"
