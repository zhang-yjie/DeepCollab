# -*- coding: utf-8 -*-
"""v3.65 计划进度展示：plan / step_done 工具行为金标（金标集永久保留）。

覆盖：工具注册与 plan 档可见性、参数校验、plan_list 写入与 plan_emitted 事件、
修订语义（全量替换 + 重置完成态）、step_done 幂等/错误路径、归一化 done 字段。
"""
import pytest

from backend.core.context import fsm_ctx_var, fsm_state_var


class _State:
    def __init__(self):
        self.conv_id = "test-plan"
        self.mode = "collab"
        self.plan_list = []


class _Ctx:
    def __init__(self, ws):
        self.websocket = ws


def _setup(ws=None):
    from conftest import FakeWs

    ws = ws or FakeWs()
    state, ctx = _State(), _Ctx(ws)
    tok_s = fsm_state_var.set(state)
    tok_c = fsm_ctx_var.set(ctx)
    return state, ctx, ws, tok_s, tok_c


def _teardown(tok_s, tok_c):
    fsm_state_var.reset(tok_s)
    fsm_ctx_var.reset(tok_c)


@pytest.fixture
def tools():
    from backend.tools import tool_registry

    return tool_registry


def _emitted_plan(ws):
    return [e for e in ws.sent if e.get("type") == "plan_emitted"]




def test_registered_and_visible_in_plan_mode(tools):
    from backend.tools.base import strip_tool_prefix

    assert tools.get("plan") is not None
    assert tools.get("step_done") is not None
    names = [strip_tool_prefix(s["function"]["name"]) for s in tools.list_openai_schemas(only_readonly=True)]
    assert "plan" in names and "step_done" in names
    assert tools.get("plan").permissions == {"read"}
    assert tools.get("step_done").permissions == {"read"}




@pytest.mark.asyncio
async def test_plan_rejects_bad_args(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan = tools.get("plan")
        r = await plan.execute(steps=[])
        assert not r.success and "非空" in r.message
        r = await plan.execute(steps="oops")
        assert not r.success
        r = await plan.execute(steps=[{"step": "  "}])
        assert not r.success and "step" in r.message
        r = await plan.execute(step="no steps key")
        assert not r.success
        assert state.plan_list == []
        assert _emitted_plan(ws) == []
    finally:
        _teardown(ts, tc)


@pytest.mark.asyncio
async def test_plan_writes_state_and_emits(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan = tools.get("plan")
        r = await plan.execute(steps=[
            {"step": "分析需求"},
            {"step": "实现", "verifiable": "测试通过"},
        ])
        assert r.success
        assert len(r.data["plan_list"]) == 2
        assert state.plan_list == r.data["plan_list"]
        assert all(item["done"] is False for item in state.plan_list)
        assert state.plan_list[0]["id"] == 1
        evs = _emitted_plan(ws)
        assert len(evs) == 1
        assert evs[0]["conversation_id"] == "test-plan"
        assert evs[0]["plan_list"] == state.plan_list
        assert evs[0]["mode"] == "collab"
    finally:
        _teardown(ts, tc)


@pytest.mark.asyncio
async def test_plan_replace_resets_done(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan, step_done = tools.get("plan"), tools.get("step_done")
        await plan.execute(steps=[{"step": "a"}, {"step": "b"}])
        await step_done.execute(step_id=1)
        assert state.plan_list[0]["done"] is True
        r = await plan.execute(steps=[{"step": "x"}, {"step": "y"}, {"step": "z"}])
        assert r.success
        assert len(state.plan_list) == 3
        assert all(item["done"] is False for item in state.plan_list)
    finally:
        _teardown(ts, tc)


@pytest.mark.asyncio
async def test_plan_without_fsm_context(tools):
    r = await tools.get("plan").execute(steps=[{"step": "x"}])
    assert not r.success and "上下文" in r.message




@pytest.mark.asyncio
async def test_step_done_marks_and_emits(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan, step_done = tools.get("plan"), tools.get("step_done")
        await plan.execute(steps=[{"step": "a"}, {"step": "b"}])
        ws.sent.clear()
        r = await step_done.execute(step_id=2, result="搞定")
        assert r.success
        assert state.plan_list[1]["done"] is True
        assert state.plan_list[1]["result"] == "搞定"
        evs = _emitted_plan(ws)
        assert len(evs) == 1
        assert evs[0]["plan_list"][1]["done"] is True
    finally:
        _teardown(ts, tc)


@pytest.mark.asyncio
async def test_step_done_idempotent_no_resend(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan, step_done = tools.get("plan"), tools.get("step_done")
        await plan.execute(steps=[{"step": "a"}])
        await step_done.execute(step_id=1)
        n = len(ws.sent)
        r = await step_done.execute(step_id=1)
        assert r.success
        assert len(ws.sent) == n  
    finally:
        _teardown(ts, tc)


@pytest.mark.asyncio
async def test_step_done_unknown_id(tools):
    state, ctx, ws, ts, tc = _setup()
    try:
        plan, step_done = tools.get("plan"), tools.get("step_done")
        await plan.execute(steps=[{"step": "a"}])
        r = await step_done.execute(step_id=99)
        assert not r.success and "99" in r.message and "1" in r.message
        r = await step_done.execute(step_id="abc")
        assert not r.success and "整数" in r.message
        r = await step_done.execute()
        assert not r.success
    finally:
        _teardown(ts, tc)




def test_normalize_adds_done_field():
    from backend.orchestration.schema_check import validate_plan_list
    from backend.orchestration.delegate import parse_expert_output
    from backend.orchestration.handlers.analyze import extract_plan_list

    ok, err = validate_plan_list([{"id": 1, "step": "s", "done": True}])
    assert not err
    assert ok[0]["done"] is True

    ok2, err2 = validate_plan_list(["plain"])
    assert not err2 and ok2[0]["done"] is False

    ex = extract_plan_list('{"plan_list":[{"step":"a"}]}')
    assert ex and ex[0]["done"] is False

    pe = parse_expert_output('{"plan_list":["x"]}')
    assert pe["plan_list"][0]["done"] is False


def test_plan_tool_does_not_trust_done_or_verification():
    import asyncio
    from types import SimpleNamespace
    from backend.core.context import fsm_ctx_var, fsm_state_var
    from backend.tools.plan_tools import PlanTool

    state = SimpleNamespace(plan_list=[], conv_id="c", mode="build")
    ctx = SimpleNamespace(websocket=None)
    state_token = fsm_state_var.set(state)
    ctx_token = fsm_ctx_var.set(ctx)
    try:
        result = asyncio.run(PlanTool().execute(steps=[{
            "step": "new", "done": True, "verification": {"verified": True},
        }]))
    finally:
        fsm_state_var.reset(state_token)
        fsm_ctx_var.reset(ctx_token)
    assert result.success
    assert result.data["plan_list"][0]["done"] is False
    assert "verification" not in result.data["plan_list"][0]
