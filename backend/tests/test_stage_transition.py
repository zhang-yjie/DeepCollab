"""阶段流转测试：request_stage_transition 锚点、语义路由、引擎裁决与回退。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from backend.collaboration import flow as F
from backend.orchestration.anchors import anchor_registry
from backend.tests.test_skill_stage_flow import (
    _FakeCtx,
    _FakeDef,
    _FakeInst,
    _MD,
)


def _run(coro):
    return asyncio.run(coro)


class _FakeState:
    def __init__(self):
        self.conv_id = "conv_T"
        self._turn_t0 = None
        self.cost_total = 0.0
        self.tokens_by_role = {}
        self.turn_done = False


class _FakeRegistry:
    def __init__(self, definition):
        self._d = definition

    def get(self, skill_id):
        return self._d

    def origin(self, skill_id):
        return "user"


class _FakeArbiter:
    def __init__(self, inst):
        self._inst = inst
        self.released = []

    def active_instance(self, conv_id):
        return self._inst

    def release(self, conv_id, reason=""):
        self.released.append((conv_id, reason))
        return True


class _FakeRuntime:
    def __init__(self, inst):
        self.arbiter = _FakeArbiter(inst)
        self.saved = []

    def update_slots(self, instance_id, slots):
        self.saved.append((instance_id, dict(slots)))
        self.arbiter._inst.slots = dict(slots)
        return self.arbiter._inst


class _LocalSvc:
    def __init__(self, inst):
        self.runtime = _FakeRuntime(inst)
        self.registry = None


_ACCEPT_MD = _MD.replace("    content: 澄清需求并固化规格\n",
                         "    content: 澄清需求并固化规格\n    accept: true\n")


def _slots(idx=0, verdict="pass", with_acc=True):
    history = [{"stage_id": "requirement", "stage_title": "需求分析",
                "text": "规格已完成"}]
    if idx >= 1:
        history.append({"stage_id": "implement", "stage_title": "实施",
                        "text": "实施已完成"})
    acceptances = [{"stage_id": "requirement", "verdict": verdict, "text": ""}]
    if idx >= 1:
        acceptances.append({"stage_id": "implement", "verdict": "pass",
                            "text": ""})
    return {"flow_state": {"stage_index": idx, "awaiting": True,
                           "await_type": "stage", "history": history,
                           "acceptances": acceptances if with_acc else []}}


@pytest.fixture
def env(tmp_path, monkeypatch):
    pkg = tmp_path / "test-skill"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_MD, encoding="utf-8")
    definition = _FakeDef(pkg)
    inst = _FakeInst()
    inst.skill_id = "test-skill"
    svc = _LocalSvc(inst)
    svc.registry = _FakeRegistry(definition)
    monkeypatch.setattr("backend.skill_engine.service.get_skill_service",
                        lambda: svc)
    calls = []
    final_calls = []

    async def fake_run_stage(state, ctx, definition, stage, history, body,
                             user_input, exec_role="", position="",
                             context_block="", temp_dir=""):
        calls.append({"stage": stage.id, "user_input": user_input,
                      "history": [dict(h) for h in history]})
        if getattr(state, "_req_next", False):
            state._req_next = False
            state.stage_transition_request = {"stage": "next",
                                              "reason": "用户确认推进"}
        if getattr(state, "_req_rewind", False):
            state._req_rewind = False
            state.stage_transition_request = {"stage": "requirement",
                                              "reason": "需求变了"}
        return {"text": f"{stage.id} 的结果输出", "reasoning": ""}

    async def fake_run_acceptance(state, ctx, definition, stage, body, text):
        v = getattr(state, "_acc_verdict", "pass")
        return {"text": f"verdict: {v}\n验收结论", "reasoning": ""}

    async def fake_run_final(state, ctx, definition, body, final_exit, history,
                             exec_role="", stages=None, acceptances=None):
        final_calls.append({"stages": stages, "acceptances": acceptances})
        return {"text": "verdict: pass\n任务验收通过", "reasoning": ""}

    monkeypatch.setattr(F, "_run_stage", fake_run_stage)
    monkeypatch.setattr(F, "_run_acceptance", fake_run_acceptance)
    monkeypatch.setattr(F, "_run_final_acceptance", fake_run_final)
    park_calls = []

    async def fake_run_park_note(state, ctx, definition, stage, exec_role, *,
                                 situation, accept_text, stage_text):
        park_calls.append({"stage": stage.id, "exec_role": exec_role,
                           "situation": situation,
                           "accept_text": accept_text,
                           "stage_text": stage_text})
        return {"text": f"停靠说明：{stage.title} 验收未通过，"
                        "可回复修改意见或确认继续。",
                "reasoning": ""}

    monkeypatch.setattr(F, "_run_park_note", fake_run_park_note)
    ctx = _FakeCtx()
    state = _FakeState()
    events = []

    async def emit_fn(ev):
        events.append(ev)

    def set_slots(slots):
        new_inst = _FakeInst(slots)
        new_inst.skill_id = "test-skill"
        svc.runtime.arbiter._inst = new_inst
        svc.runtime.arbiter.released = []

    return {"svc": svc, "inst": inst, "calls": calls, "ctx": ctx,
            "state": state, "events": events, "emit_fn": emit_fn,
            "def": definition, "tmp": tmp_path, "final_calls": final_calls,
            "park_calls": park_calls, "set_slots": set_slots}


def _call_transition(state, ctx, args):
    return _run(anchor_registry.call("request_stage_transition", state, ctx,
                                     args))


def test_guard_rejects_bad_args(env):
    state, ctx = env["state"], env["ctx"]
    r = _call_transition(state, ctx, {"stage": "next", "reason": ""})
    assert r["success"] is False and "reason" in r["summary"]
    r = _call_transition(state, ctx, {"stage": "", "reason": "x"})
    assert r["success"] is False and "stage" in r["summary"]
    r = _call_transition(state, ctx, {"stage": "nope", "reason": "x"})
    assert r["success"] is False and "未知阶段" in r["summary"]
    r = _call_transition(state, ctx, {"stage": "implement", "reason": "x"})
    assert r["success"] is False and "不是已完成的历史阶段" in r["summary"]


def test_guard_rejects_duplicate_and_no_instance(env, monkeypatch):
    state, ctx = env["state"], env["ctx"]
    state.stage_transition_request = {"stage": "next", "reason": "y"}
    r = _call_transition(state, ctx, {"stage": "next", "reason": "x"})
    assert r["success"] is False and "已记录" in r["summary"]
    state.stage_transition_request = None

    class _EmptyArbiter:
        def active_instance(self, conv_id):
            return None

    empty_svc = SimpleNamespace(runtime=SimpleNamespace(arbiter=_EmptyArbiter()),
                                registry=env["svc"].registry)
    monkeypatch.setattr("backend.skill_engine.service.get_skill_service",
                        lambda: empty_svc)
    r = _call_transition(state, ctx, {"stage": "next", "reason": "x"})
    assert r["success"] is False and "没有进行中的阶段流程" in r["summary"]


def test_execute_records_request(env):
    r = _call_transition(env["state"], env["ctx"],
                         {"stage": "next", "reason": "用户确认"})
    assert r["success"] is True and r["action"] == "recorded"
    assert env["state"].stage_transition_request == {"stage": "next",
                                                     "reason": "用户确认"}


def test_tool_registered_with_write_permission():
    from backend.tools import MAIN_TOOLSET, tool_registry

    assert "request_stage_transition" in MAIN_TOOLSET
    tool = tool_registry.get("request_stage_transition")
    assert tool is not None and tool.permissions == {"write"}
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in tool_registry.list_openai_schemas()}
    assert "request_stage_transition" in names


def test_awaiting_non_confirm_enters_router_turn(env):
    env["set_slots"](_slots())
    _run(F.run_flow_turn("conv_T", "把权限部分再展开讲讲", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    c = env["calls"][0]
    assert c["stage"] == "requirement"
    assert "路由规则" in c["user_input"]
    assert "把权限部分再展开讲讲" in c["user_input"]
    assert "request_stage_transition" in c["user_input"]


def test_next_request_advances_after_park(env):
    env["set_slots"](_slots())
    env["state"]._req_next = True
    out = _run(F.run_flow_turn("conv_T", "推进到下一阶段", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert [c["stage"] for c in env["calls"]] == ["requirement", "implement"]
    assert "用户要求推进" in env["calls"][1]["user_input"]
    assert out["stage"] == "implement" and out["awaiting_confirm"] is True
    saved = env["svc"].runtime.saved[-1][1]["flow_state"]
    assert saved["stage_index"] == 1 and saved["awaiting"] is True
    hist = {h["stage_id"]: h["text"] for h in saved["history"]}
    assert hist["requirement"] == "规格已完成"
    assert "implement" in hist


def test_next_request_blocked_when_acceptance_failed(env):
    pkg = env["tmp"] / "acc-blocked"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_ACCEPT_MD, encoding="utf-8")
    definition = _FakeDef(pkg)
    env["svc"].registry._d = definition
    env["set_slots"](_slots(verdict="fail"))
    env["state"]._req_next = True
    out = _run(F.run_flow_turn("conv_T", "推进到下一阶段", env["emit_fn"],
                               env["state"], env["ctx"], definition))
    assert out.get("transition_blocked") is True
    assert out["stage"] == "requirement" and out["awaiting_confirm"] is True
    saved = env["svc"].runtime.saved[-1][1]["flow_state"]
    assert saved["stage_index"] == 0 and saved["awaiting"] is True
    speakers = [m["kw"].get("speaker") for m in env["ctx"].memory.messages]
    assert "system" not in speakers
    notes = [m for m in env["ctx"].memory.messages
             if m["content"].startswith("停靠说明")]
    assert notes and notes[0]["kw"].get("speaker") == "expert"
    assert "推进请求未生效" in env["park_calls"][0]["situation"]


def test_rewind_request_restarts_target_stage(env):
    env["set_slots"](_slots(idx=1))
    env["state"]._req_rewind = True
    out = _run(F.run_flow_turn("conv_T", "需求要重新确认", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert [c["stage"] for c in env["calls"]] == ["implement", "requirement"]
    assert "回退理由：需求变了" in env["calls"][1]["user_input"]
    assert "需求要重新确认" in env["calls"][1]["user_input"]
    assert out["stage"] == "requirement"
    saved = env["svc"].runtime.saved[-1][1]["flow_state"]
    assert saved["stage_index"] == 0
    assert [h["stage_id"] for h in saved["history"]] == ["requirement"]
    assert all(a["stage_id"] != "implement" for a in saved["acceptances"])


def test_next_request_at_last_stage_runs_final_gate(env):
    env["def"].final_accept = SimpleNamespace(exit="全部通过", role="expert")
    env["set_slots"](_slots(idx=1))
    env["state"]._req_next = True
    out = _run(F.run_flow_turn("conv_T", "收尾推进", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out.get("final_accepted") is True
    assert len(env["final_calls"]) == 1


def test_acceptance_three_consecutive_fails_park(env):
    pkg = env["tmp"] / "acc-skill"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_ACCEPT_MD, encoding="utf-8")
    env["svc"].registry._d = _FakeDef(pkg)
    env["set_slots"]({"flow_state": {"stage_index": 0, "awaiting": True,
                                     "await_type": "stage", "history": [],
                                     "acceptances": [], "accept_fails": {}}})
    env["state"]._acc_verdict = "fail"
    out = None
    for _ in range(3):
        out = _run(F.run_flow_turn("conv_T", "还是有问题", env["emit_fn"],
                                   env["state"], env["ctx"],
                                   env["svc"].registry._d))
    assert out.get("accept_fail_parked") is True
    saved = env["svc"].runtime.saved[-1][1]["flow_state"]
    assert saved["accept_fails"]["requirement"] == 3
    all_text = "\n".join(m["content"] for m in env["ctx"].memory.messages)
    assert "停靠说明：需求分析 验收未通过" in all_text
    notes = [m for m in env["ctx"].memory.messages
             if m["content"].startswith("停靠说明")]
    assert notes and notes[0]["kw"].get("speaker") == "expert"
    assert env["park_calls"][0]["accept_text"] == "verdict: fail\n验收结论"


def test_runtime_repair_only_for_user_origin(tmp_path, monkeypatch):
    pkg = tmp_path / "s"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_MD, encoding="utf-8")
    definition = SimpleNamespace(package_dir=str(pkg), skill_id="s")
    calls = []
    monkeypatch.setattr("backend.skill_engine.autorepair.repair_package",
                        lambda d, sid: calls.append(sid) or [])
    svc_user = SimpleNamespace(
        registry=SimpleNamespace(origin=lambda sid: "user"),
        reload=lambda: None)
    F._try_runtime_repair(svc_user, definition)
    assert calls == ["s"]
    calls.clear()
    svc_builtin = SimpleNamespace(
        registry=SimpleNamespace(origin=lambda sid: "builtin"),
        reload=lambda: None)
    F._try_runtime_repair(svc_builtin, definition)
    assert calls == []
    F._try_runtime_repair(SimpleNamespace(), definition)
    assert calls == []
