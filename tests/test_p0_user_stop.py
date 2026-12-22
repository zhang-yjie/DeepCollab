# -*- coding: utf-8 -*-
"""C1 验收闭环测试（验收文档 §8 F7 / §6 D8 / 附录 C1）：用户主动停止当前任务。

覆盖：
1. _mark_user_stop：stop 消息 → abort_reason=user + pipeline_abort(user) 事件；已置 abort 不覆盖不重复推
2. run_role_turn 无工具分支：LLM 流式被 cancel 提前结束 → result["stopped"]=True + ABORT(user)
3. run_role_turn 有工具分支：while 顶部 cancel 检查 → 同上
4. 断线取消（cancel_event 置位但 user_stop_event 未置）→ 不误判为用户停止
5. fsm 调用点短路回归：run_role_turn 的 error 短路检查均含 abort_reason（静态回归保护）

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
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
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
    """支持 send_json + receive_json（receive 立即返回 stop 消息，模拟用户点击停止）。"""

    def __init__(self, replies=None):
        self.sent = []
        self._replies = list(replies or [])

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        if self._replies:
            return self._replies.pop(0)
        await asyncio.sleep(3600)  


class FakeLLM:
    """流式 LLM：响应 cancel_event（置位后提前终止），模拟真实 client 的协作取消。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        for _ in range(10000):
            if cancel_event is not None and cancel_event.is_set():
                return  
            await asyncio.sleep(0.001)
        yield ("text", "OK")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5})


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs([{"type": "stop", "conversation_id": "c1"}])
    return mm, st, ws


def _make_ctx(mm, ws, msg="请完成任务", conv_id="c1"):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=FakeLLM(),
        config=_CFG,
        conv_id=conv_id,
        user_message=msg,
        workspace=os.path.join(tempfile.gettempdir(), "dc_user_stop"),
    )


def _new_state(conv_id="c1"):
    from backend.orchestration.state import PipelineState

    return PipelineState(conv_id=conv_id, started_at=int(time.time()))




@pytest.mark.asyncio
async def test_mark_user_stop_sets_abort_and_emits(tmp_path):
    from backend.orchestration.role_runner import _mark_user_stop

    state = _new_state()
    ws = FakeWs([])
    user_stop = asyncio.Event()
    user_stop.set()
    assert await _mark_user_stop(state, ws, user_stop) is True
    assert state.abort_reason == "user"
    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert len(aborts) == 1
    assert aborts[0]["abort_reason"] == "user"
    assert aborts[0]["conversation_id"] == "c1"


@pytest.mark.asyncio
async def test_mark_user_stop_not_triggered_without_user_stop_event(tmp_path):
    """断线取消（cancel_event 置位、user_stop_event 未置）→ 不误判为用户停止。"""
    from backend.orchestration.role_runner import _mark_user_stop

    state = _new_state()
    ws = FakeWs([])
    user_stop = asyncio.Event()  
    assert await _mark_user_stop(state, ws, user_stop) is False
    assert state.abort_reason is None
    assert not [e for e in ws.sent if e.get("type") == "pipeline_abort"]


@pytest.mark.asyncio
async def test_mark_user_stop_no_override_existing_abort(tmp_path):
    """已置 abort_reason（如预算熔断）→ 不覆盖、不重复推事件。"""
    from backend.orchestration.role_runner import _mark_user_stop

    state = _new_state()
    state.abort_reason = "budget"
    ws = FakeWs([])
    user_stop = asyncio.Event()
    user_stop.set()
    assert await _mark_user_stop(state, ws, user_stop) is True
    assert state.abort_reason == "budget"
    assert not [e for e in ws.sent if e.get("type") == "pipeline_abort"]




@pytest.mark.asyncio
async def test_run_role_turn_stop_no_tools(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    mm, st, ws = _make_env(str(tmp_path))
    ctx = _make_ctx(mm, ws)
    state = _new_state()
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    assert result.get("stopped") is True
    assert state.abort_reason == "user"
    assert "已停止生成" in (result.get("text") or "")
    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert len(aborts) == 1 and aborts[0]["abort_reason"] == "user"




@pytest.mark.asyncio
async def test_run_role_turn_stop_with_tools(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    mm, st, ws = _make_env(str(tmp_path))
    ctx = _make_ctx(mm, ws)
    state = _new_state()
    rc = build_role_context("main", ctx, effort="high")
    tools = [{
        "type": "function",
        "function": {"name": "file_read", "description": "read", "parameters": {"type": "object", "properties": {}}},
    }]
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], tools)
    assert result.get("stopped") is True
    assert state.abort_reason == "user"
    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort"]
    assert len(aborts) == 1 and aborts[0]["abort_reason"] == "user"


@pytest.mark.asyncio
async def test_user_stop_persists_partial_response(tmp_path):
    from backend.orchestration.fsm import FsmContext, _run_autonomy
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm, st, ws = _make_env(str(tmp_path))
    conv = mm.create_conversation()
    conv_id = conv["id"]
    state = PipelineState(conv_id=conv_id, mode="solo", active_role="main")
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=FakeLLM(),
        config=_CFG,
        conv_id=conv_id,
        user_message="请完成任务",
        workspace=str(tmp_path),
    )

    async def stopped_turn(*args, **kwargs):
        state.abort_reason = "user"
        return {"text": "已经输出的内容\n已停止生成。", "reasoning": "思考片段", "stopped": True}

    import backend.orchestration.role_runner as role_runner

    original = role_runner.run_role_turn
    role_runner.run_role_turn = stopped_turn
    try:
        await _run_autonomy(state, ctx, PipelineStore(mm.conn, mm.conn_lock))
    finally:
        role_runner.run_role_turn = original

    messages = mm.get_messages(conv_id)
    assert len(messages) == 1
    assert messages[0]["role"] == "assistant"
    assert messages[0]["content"] == "已经输出的内容\n已停止生成。"
    assert messages[0]["msg_type"] == "interrupted"
    assert messages[0]["reasoning_content"] == "思考片段"


@pytest.mark.asyncio
async def test_user_stop_without_response_does_not_persist_empty_message(tmp_path):
    from backend.orchestration.fsm import FsmContext, _run_autonomy
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm, st, ws = _make_env(str(tmp_path))
    conv = mm.create_conversation()
    conv_id = conv["id"]
    state = PipelineState(conv_id=conv_id, mode="solo", active_role="main")
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=FakeLLM(),
        config=_CFG,
        conv_id=conv_id,
        user_message="请完成任务",
        workspace=str(tmp_path),
    )

    async def stopped_turn(*args, **kwargs):
        state.abort_reason = "user"
        return {"text": "", "reasoning": "", "stopped": True}

    import backend.orchestration.role_runner as role_runner

    original = role_runner.run_role_turn
    role_runner.run_role_turn = stopped_turn
    try:
        await _run_autonomy(state, ctx, PipelineStore(mm.conn, mm.conn_lock))
    finally:
        role_runner.run_role_turn = original

    assert mm.get_messages(conv_id) == []




def test_fsm_call_sites_short_circuit_on_abort():
    """fsm.py 所有 run_role_turn 的 error 短路检查均含 abort_reason（C1 短路链）。"""
    src = open(os.path.join(BACKEND_ROOT, "backend", "orchestration", "fsm.py"), encoding="utf-8").read()
    n_checks = src.count('result.get("error") or state.abort_reason')
    
    
    assert n_checks == 1, f"fsm 短路检查数量异常：预期 1 处（_run_autonomy），实际 {n_checks}"







class _BlockingStream:
    """模拟"思考中"的慢流：__anext__ 永不返回（阻塞在底层 socket receive）。

    真实 OpenAI SDK 流在模型思考/网络拥塞时正是这个行为——这正是旧实现
    "点停止无效"的场景。
    """

    def __init__(self, chunks=None, block_forever=False):
        self._chunks = list(chunks or [])
        self._block_forever = block_forever
        self.closed = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._chunks:
            return self._chunks.pop(0)
        if self._block_forever:
            await asyncio.sleep(3600)  
        raise StopAsyncIteration

    async def close(self):
        self.closed = True


@pytest.mark.asyncio
async def test_iter_with_cancel_breaks_blocked_stream():
    """思考中（流阻塞无 chunk）→ 置 cancel_event → 迭代立即结束（不依赖 chunk 到达）。"""
    from backend.llm.client import _iter_with_cancel

    cancel = asyncio.Event()
    stream = _BlockingStream(block_forever=True)

    async def _consume():
        got = []
        async for chunk, cancelled in _iter_with_cancel(stream, cancel):
            got.append((chunk, cancelled))
        return got

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.05)  
    assert not task.done()
    cancel.set()  
    got = await asyncio.wait_for(task, timeout=2.0)  
    assert got == [(None, True)]


@pytest.mark.asyncio
async def test_iter_with_cancel_passthrough_normal_stream():
    """正常流：chunk 逐个透传，取消标志为 False。"""
    from backend.llm.client import _iter_with_cancel

    stream = _BlockingStream(chunks=["a", "b", "c"])
    got = [chunk async for chunk, cancelled in _iter_with_cancel(stream, None)]
    assert got == ["a", "b", "c"]
    
    cancel = asyncio.Event()
    got2 = [chunk async for chunk, cancelled in _iter_with_cancel(stream, cancel)]
    assert got2 == []


@pytest.mark.asyncio
async def test_iter_with_cancel_cancel_during_slow_chunks():
    """流间歇发 chunk（非阻塞但慢）→ cancel 在下一次迭代前生效。"""
    from backend.llm.client import _iter_with_cancel

    class _SlowStream:
        def __init__(self):
            self.i = 0

        def __aiter__(self):
            return self

        async def __anext__(self):
            if self.i < 1:
                self.i += 1
                return "first"
            await asyncio.sleep(3600)

    cancel = asyncio.Event()
    stream = _SlowStream()
    got = []

    async def _consume():
        async for chunk, cancelled in _iter_with_cancel(stream, cancel):
            got.append((chunk, cancelled))

    task = asyncio.create_task(_consume())
    await asyncio.sleep(0.05)
    cancel.set()
    await asyncio.wait_for(task, timeout=2.0)
    assert got[0] == ("first", False)
    assert got[-1] == (None, True)


@pytest.mark.asyncio
async def test_create_with_retry_cancellable_during_request():
    """请求建立阶段（_create_with_retry 的 factory 挂起）→ cancel 立即抛 _RequestCancelled。"""
    from backend.llm.client import LLMManager, _RequestCancelled

    cancel = asyncio.Event()
    client = LLMManager()

    async def _hanging_factory(_ov=None):
        await asyncio.sleep(3600)  

    async def _call():
        return await client._create_with_retry(_hanging_factory, cancel_event=cancel)

    task = asyncio.create_task(_call())
    await asyncio.sleep(0.05)
    cancel.set()
    with pytest.raises(_RequestCancelled):
        await asyncio.wait_for(task, timeout=2.0)


@pytest.mark.asyncio
async def test_create_with_retry_no_cancel_event_unchanged():
    """未传 cancel_event → 行为不变（原样 await factory）。"""
    from backend.llm.client import LLMManager

    client = LLMManager()

    async def _ok_factory(_ov=None):
        return "stream"

    assert await client._create_with_retry(_ok_factory) == "stream"
