# -*- coding: utf-8 -*-
"""纯思考泄漏守卫回归测试（role_runner.py reasoning-heavy guard 分支）。

场景：模型一轮流式结束后仅输出 reasoning（无正文 text 也无 tool_calls）——
旧行为以空文本静默收尾（turn 无疾而终）。修复：检测到「纯思考泄漏」注入
精简提示最多重试 6 次（第 1 次立即，其后 2/4/8/8/8s 退避）收敛到行动/正文；
仍失败则给用户明确提示而非静默结束。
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


class _AlwaysPureThinkingLLM:
    """每轮只输出 reasoning（无正文/无工具）→ 重试 6 次后应明确提示收尾。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("reasoning_start", "")
        yield ("reasoning", f"第{self.calls}轮纯思考……")
        yield ("reasoning_end", "")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 0, "reasoning_tokens": 50, "total_tokens": 60})


class _PureThinkingThenTextLLM:
    """第 1 轮仅思考，第 2 轮思考+正文 → 收敛到正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("reasoning_start", "")
        yield ("reasoning", f"第{self.calls}轮思考")
        yield ("reasoning_end", "")
        if self.calls > 1:
            yield ("text", "已处理完成：正文已输出。")
        yield ("usage", {
            "prompt_tokens": 10,
            "completion_tokens": 0 if self.calls == 1 else 10,
            "reasoning_tokens": 50,
            "total_tokens": 60,
        })


class _PureThinkingThenToolLLM:
    """第 1 轮仅思考，第 2 轮思考+工具调用 → 收敛到行动并执行工具。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("reasoning_start", "")
        yield ("reasoning", f"第{self.calls}轮思考")
        yield ("reasoning_end", "")
        if self.calls == 1:
            pass
        elif self.calls == 2:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c2", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
        else:
            yield ("text", "已读取文件。")
        yield ("usage", {
            "prompt_tokens": 10,
            "completion_tokens": 0 if self.calls == 1 else 5,
            "reasoning_tokens": 50,
            "total_tokens": 60,
        })


class _PureThinkingUntilLastRetryLLM:
    """前 6 次调用仅思考，第 7 次（第 6 次重试）才给正文 → 应返回正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("reasoning_start", "")
        yield ("reasoning", f"第{self.calls}轮纯思考……")
        yield ("reasoning_end", "")
        if self.calls >= 7:
            yield ("text", "最后一次重试拿到正文。")
        yield ("usage", {
            "prompt_tokens": 10,
            "completion_tokens": 0 if self.calls < 7 else 10,
            "reasoning_tokens": 50,
            "total_tokens": 60,
        })


class _CancelOnFirstCallLLM:
    """首轮纯思考并置位 cancel_event → 退避期间应立即中断，不再继续重试。"""

    def __init__(self, cancel_event):
        self.calls = 0
        self._cancel = cancel_event

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        self._cancel.set()
        yield ("reasoning_start", "")
        yield ("reasoning", f"第{self.calls}轮纯思考……")
        yield ("reasoning_end", "")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 0, "reasoning_tokens": 50, "total_tokens": 60})


def _env(tmp, llm):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id="c-thinking", user_message="读一下 x.py", workspace=tmp,
    )
    state = PipelineState(conv_id="c-thinking")
    return state, ctx, ws


_TOOLS = [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}]


@pytest.mark.asyncio
async def test_pure_thinking_always_leaks_retries_then_notifies(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _AlwaysPureThinkingLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], _TOOLS)
    assert llm.calls == 7, f"纯思考泄漏应重试 6 次，实际调用 {llm.calls} 次"
    assert result.get("text") and "仅进行了思考" in result.get("text"), \
        f"重试仍失败应给明确提示，实际: {result.get('text')!r}"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event"]
    assert not tool_events, "纯思考泄漏不应执行任何工具"


@pytest.mark.asyncio
async def test_pure_thinking_retry_converges_to_text(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _PureThinkingThenTextLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], _TOOLS)
    assert llm.calls == 2, f"应注入精简提示重试一次，实际调用 {llm.calls} 次"
    assert result.get("text") == "已处理完成：正文已输出。"
    assert "仅进行了思考" not in (result.get("text") or ""), "重试成功不应出现泄漏提示"


@pytest.mark.asyncio
async def test_pure_thinking_retry_converges_to_tool(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    (tmp_path / "x.py").write_text("print('hi')\n", encoding="utf-8")
    llm = _PureThinkingThenToolLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "读一下 x.py"}], _TOOLS)
    assert llm.calls >= 2, f"应注入精简提示重试一次，实际调用 {llm.calls} 次"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event" and e.get("name") == "file_read"]
    assert tool_events, "重试恢复的 file_read 应执行"
    assert any(e.get("status") in ("done", "error") for e in tool_events), "file_read 应有执行结果"
    assert result.get("text") == "已读取文件。"


@pytest.mark.asyncio
async def test_pure_thinking_no_tools_retries_then_notifies(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _AlwaysPureThinkingLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    assert llm.calls == 7, f"无工具轮纯思考泄漏应重试 6 次，实际调用 {llm.calls} 次"
    assert result.get("text") and "仅进行了思考" in result.get("text"), \
        f"无工具轮重试仍失败应给明确提示，实际: {result.get('text')!r}"


@pytest.mark.asyncio
async def test_pure_thinking_no_tools_retry_converges_to_text(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _PureThinkingThenTextLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    assert llm.calls == 2, f"无工具轮应注入精简提示重试一次，实际调用 {llm.calls} 次"
    assert result.get("text") == "已处理完成：正文已输出。"
    assert "仅进行了思考" not in (result.get("text") or ""), "重试成功不应出现泄漏提示"


@pytest.mark.asyncio
async def test_pure_thinking_converges_on_last_retry(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _PureThinkingUntilLastRetryLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], _TOOLS)
    assert llm.calls == 7, f"应重试到第 6 次才收敛，实际调用 {llm.calls} 次"
    assert result.get("text") == "最后一次重试拿到正文。", f"实际: {result.get('text')!r}"
    assert "仅进行了思考" not in (result.get("text") or ""), "重试成功不应出现泄漏提示"


@pytest.mark.asyncio
async def test_pure_thinking_retry_stops_on_cancel(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    ev = asyncio.Event()
    llm = _CancelOnFirstCallLLM(ev)
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    try:
        await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}],
                            _TOOLS, external_cancel=ev)
    except Exception:
        pass
    assert llm.calls == 2, f"停止后应中断剩余重试，实际调用 {llm.calls} 次"
