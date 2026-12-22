# -*- coding: utf-8 -*-
"""空响应守卫回归测试（role_runner.py empty-response guard 分支）。

场景：模型一轮流式结束后既无正文、无 reasoning，也无 tool_calls（上游流式响应异常）。
旧行为以空文本静默收尾（turn 无疾而终）。修复：注入提示最多重试 2 次（保持原思考档位，
不关闭思考）；仍失败则给用户明确提示而非静默结束。
"""
import asyncio
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "guards": {"max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
    "llm_retry": {"retry_window_s": 1.0, "backoff_base_s": 0.01, "backoff_max_s": 0.02},
}


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


class _AlwaysEmptyLLM:
    """每轮都返回空（无正文/无 reasoning/无工具调用），usage 全 0。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("usage", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})


class _EmptyThenTextLLM:
    """第 1 轮空响应，第 2 轮给出正文 → 收敛到正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.calls > 1:
            yield ("text", "已处理完成：正文已输出。")
        yield ("usage", {
            "prompt_tokens": 10,
            "completion_tokens": 0 if self.calls == 1 else 10,
            "total_tokens": 60,
        })


class _EmptyThenToolLLM:
    """第 1 轮空响应，第 2 轮给出工具调用，第 3 轮收尾正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.calls == 2:
            yield ("tool_calls", [{
                "id": "c2", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
        elif self.calls > 2:
            yield ("text", "已读取文件。")
        yield ("usage", {
            "prompt_tokens": 10,
            "completion_tokens": 0 if self.calls == 1 else 5,
            "total_tokens": 60,
        })


def _env(tmp, llm):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id="c-empty", user_message="读一下 x.py", workspace=tmp,
    )
    state = PipelineState(conv_id="c-empty")
    return state, ctx, ws


_TOOLS = [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}]


@pytest.mark.asyncio
async def test_empty_response_retries_then_notifies(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _AlwaysEmptyLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], _TOOLS)
    assert llm.calls == 3, f"空响应应注入提示重试 2 次（共 3 次调用），实际调用 {llm.calls} 次"
    assert result.get("text") and "空响应" in result.get("text"), \
        f"重试仍失败应给明确提示，实际: {result.get('text')!r}"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event"]
    assert not tool_events, "空响应不应执行任何工具"


@pytest.mark.asyncio
async def test_empty_response_retry_converges_to_text(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _EmptyThenTextLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], _TOOLS)
    assert llm.calls == 2, f"应注入提示重试一次，实际调用 {llm.calls} 次"
    assert result.get("text") == "已处理完成：正文已输出。"
    assert "空响应" not in (result.get("text") or ""), "重试成功不应出现空响应提示"


@pytest.mark.asyncio
async def test_empty_response_retry_converges_to_tool(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    (tmp_path / "x.py").write_text("print('hi')\n", encoding="utf-8")
    llm = _EmptyThenToolLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "读一下 x.py"}], _TOOLS)
    assert llm.calls >= 2, f"应注入提示重试一次，实际调用 {llm.calls} 次"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event" and e.get("name") == "file_read"]
    assert tool_events, "重试恢复的 file_read 应执行"
    assert result.get("text") == "已读取文件。"


@pytest.mark.asyncio
async def test_empty_response_no_tools_retries_then_notifies(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _AlwaysEmptyLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    assert llm.calls == 3, f"无工具轮空响应应注入提示重试 2 次，实际调用 {llm.calls} 次"
    assert result.get("text") and "空响应" in result.get("text"), \
        f"无工具轮重试仍失败应给明确提示，实际: {result.get('text')!r}"


@pytest.mark.asyncio
async def test_empty_response_no_tools_converges_to_text(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _EmptyThenTextLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    assert llm.calls == 2, f"无工具轮应注入提示重试一次，实际调用 {llm.calls} 次"
    assert result.get("text") == "已处理完成：正文已输出。"
