# -*- coding: utf-8 -*-
"""工具级中断验收：只停当前工具调用，不中断整轮，中断结果回灌模型并禁止原样重放。"""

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
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


def _events(ws, mtype):
    return [e for e in ws.sent if e.get("type") == mtype]


def test_tool_stop_routes_by_tool_call_id():
    from backend.orchestration.turn_registry import (
        TurnControl, register_turn, route_turn_message, set_turn_registry,
    )

    set_turn_registry({})
    ctrl = TurnControl("c1", asyncio.Event(), asyncio.Event(), None)
    register_turn("c1", ctrl)
    ev1, ev2 = asyncio.Event(), asyncio.Event()
    ctrl.tool_cancel.update({"t1": ev1, "t2": ev2})

    hit = route_turn_message({"type": "tool_stop", "conversation_id": "c1", "tool_call_id": "t1"})

    assert hit is True
    assert ev1.is_set() is True
    assert ev2.is_set() is False
    assert ctrl.cancel_event.is_set() is False
    assert ctrl.user_stop_event.is_set() is False


def test_tool_stop_without_id_sets_all_running_tools():
    from backend.orchestration.turn_registry import (
        TurnControl, register_turn, route_turn_message, set_turn_registry,
    )

    set_turn_registry({})
    ctrl = TurnControl("c1", asyncio.Event(), asyncio.Event(), None)
    register_turn("c1", ctrl)
    ev1, ev2 = asyncio.Event(), asyncio.Event()
    ctrl.tool_cancel.update({"t1": ev1, "t2": ev2})

    assert route_turn_message({"type": "tool_stop", "conversation_id": "c1"}) is True

    assert ev1.is_set() is True
    assert ev2.is_set() is True
    assert ctrl.cancel_event.is_set() is False


def test_tool_stop_unknown_id_keeps_turn_alive():
    from backend.orchestration.turn_registry import (
        TurnControl, register_turn, route_turn_message, set_turn_registry,
    )

    set_turn_registry({})
    ctrl = TurnControl("c1", asyncio.Event(), asyncio.Event(), None)
    register_turn("c1", ctrl)
    ctrl.tool_cancel["t1"] = asyncio.Event()

    assert route_turn_message({"type": "tool_stop", "conversation_id": "c1", "tool_call_id": "t9"}) is True
    assert ctrl.tool_cancel["t1"].is_set() is False
    assert ctrl.cancel_event.is_set() is False


def test_tool_stop_without_active_turn_not_routed():
    from backend.orchestration.turn_registry import route_turn_message, set_turn_registry

    set_turn_registry({})
    assert route_turn_message({"type": "tool_stop", "conversation_id": "c-none"}) is False


def test_combined_cancel_semantics():
    from backend.core.context import combined_cancel

    turn_ev, tool_ev = asyncio.Event(), asyncio.Event()
    merged = combined_cancel(turn_ev, tool_ev)
    assert merged.is_set() is False
    tool_ev.set()
    assert merged.is_set() is True
    assert combined_cancel(None, None) is None


@pytest.mark.asyncio
async def test_exec_tool_interruptible_passes_fast_result():
    from backend.orchestration.role_runner import _exec_tool_interruptible
    from backend.tools.base import ToolResult

    async def _fast():
        return ToolResult(True, "ok")

    result, interrupted = await _exec_tool_interruptible(_fast, asyncio.Event())
    assert interrupted is False
    assert result.success is True


@pytest.mark.asyncio
async def test_exec_tool_interruptible_cancels_unresponsive_tool():
    from backend.orchestration.role_runner import _exec_tool_interruptible

    state = {"cancelled": False}
    stop_ev = asyncio.Event()

    async def _stuck():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            state["cancelled"] = True
            raise
        return None

    async def _trigger():
        await asyncio.sleep(0.05)
        stop_ev.set()

    trigger = asyncio.create_task(_trigger())
    try:
        result, interrupted = await asyncio.wait_for(
            _exec_tool_interruptible(_stuck, stop_ev, grace_s=0.1), timeout=5)
    finally:
        await trigger

    assert interrupted is True
    assert result is None
    assert state["cancelled"] is True


@pytest.mark.asyncio
async def test_command_tool_stops_on_tool_cancel(tmp_path):
    from backend.core.context import combined_cancel, tool_cancel_var, workspace_var, config_var
    from backend.tools.command_tools import CommandTool

    workspace_var.set(str(tmp_path))
    config_var.set({"command_allow_prefixes": ["python"]})
    stop_ev = asyncio.Event()
    token = tool_cancel_var.set(stop_ev)

    async def _trigger():
        await asyncio.sleep(0.8)
        stop_ev.set()

    trigger = asyncio.create_task(_trigger())
    try:
        started = time.monotonic()
        result = await asyncio.wait_for(
            CommandTool().execute(
                'python -c "import time; time.sleep(30)"',
                __conv_id__="c1", __workspace__=str(tmp_path),
                __config__={"command_allow_prefixes": ["python"]},
                __memory__=None, __tool_call_id__="t1",
            ),
            timeout=20,
        )
        elapsed = time.monotonic() - started
    finally:
        await trigger
        tool_cancel_var.reset(token)

    assert combined_cancel(None, stop_ev).is_set() is True
    assert result.success is False
    assert isinstance(result.data, dict) and result.data.get("cancelled") is True
    assert elapsed < 15


class _SlowTool:
    name = "t_slow"
    description = "slow read-only tool"
    permissions = {"read"}
    parameters = {"type": "object", "properties": {}}

    def __init__(self):
        self.calls = 0

    def get_openai_schema(self):
        return {
            "type": "function",
            "function": {"name": self.name, "description": self.description, "parameters": self.parameters},
        }

    async def execute(self, **kwargs):
        from backend.core.context import tool_cancel_var
        from backend.tools.base import ToolResult

        self.calls += 1
        stop_ev = tool_cancel_var.get()
        for _ in range(600):
            if stop_ev is not None and stop_ev.is_set():
                return ToolResult(False, "已按用户中断", {"cancelled": True})
            await asyncio.sleep(0.05)
        return ToolResult(True, "done")


_TOOL_CALL = [{
    "id": "call-1",
    "type": "function",
    "function": {"name": "t_slow", "arguments": "{}"},
}]


class _ScriptLLM:
    def __init__(self):
        self.round = 0

    async def stream_chat_with_tools(self, **kwargs):
        self.round += 1
        if self.round == 1:
            yield ("text", "")
            yield ("tool_calls", [dict(c) for c in _TOOL_CALL])
            return
        if self.round == 2:
            yield ("text", "")
            yield ("tool_calls", [dict(_TOOL_CALL[0], id="call-2")])
            return
        yield ("text", "已换思路，任务收尾")


@pytest.mark.asyncio
async def test_run_role_turn_interrupts_tool_and_blocks_replay(tmp_path):
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, build_role_context
    from backend.orchestration.state import PipelineState
    from backend.orchestration.turn_registry import (
        mark_ws_router_active, route_turn_message, set_turn_registry,
    )
    from backend.orchestration.role_runner import run_role_turn
    from backend.tools import tool_registry

    slow = _SlowTool()
    tool_registry.register(slow)
    set_turn_registry({})
    mark_ws_router_active()

    mm = MemoryManager(data_dir=str(tmp_path))
    ws = FakeWs()
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=_ScriptLLM(),
        config=_CFG,
        conv_id="c1",
        user_message="跑个慢任务",
        workspace=os.path.join(tempfile.gettempdir(), "dc_tool_stop"),
    )
    state = PipelineState(conv_id="c1", started_at=int(time.time()))
    rc = build_role_context("main", ctx, effort="high")

    async def _trigger():
        from backend.orchestration.turn_registry import get_turn_registry

        for _ in range(200):
            await asyncio.sleep(0.05)
            ctrl = get_turn_registry().get("c1")
            if ctrl is not None and "call-1" in ctrl.tool_cancel:
                route_turn_message({
                    "type": "tool_stop", "conversation_id": "c1", "tool_call_id": "call-1",
                })
                return

    trigger = asyncio.create_task(_trigger())
    try:
        result = await asyncio.wait_for(
            run_role_turn(state, ctx, rc, [{"role": "user", "content": "跑个慢任务"}],
                          [slow.get_openai_schema()]),
            timeout=60,
        )
    finally:
        trigger.cancel()
        try:
            await trigger
        except asyncio.CancelledError:
            pass

    assert slow.calls == 1, f"中断后模型原样重发的调用不应再次执行（实际执行 {slow.calls} 次）"
    assert len(result.get("tool_results") or []) == 1
    assert result["tool_results"][0]["success"] is False
    assert result["tool_results"][0]["data"]["cancelled_by_user"] is True
    assert "收尾" in (result.get("text") or "")

    msgs = [e for e in _events(ws, "tool_event") if e.get("status") == "error"]
    assert any("用户已中断" in str(e.get("message") or "") for e in msgs)
    assert any("已拦截原样重试" in str(e.get("message") or "") for e in msgs)
