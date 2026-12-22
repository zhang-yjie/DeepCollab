"""阶段流引擎测试：flow 解析 / 首轮直入第一阶段 / 阶段验收 / 任务验收 / 工具集。"""

from __future__ import annotations

import asyncio
import os

import pytest

from backend.collaboration import flow as F
from backend.orchestration.fsm import resolve_at_role


def _run(coro):
    return asyncio.run(coro)


_MD = """---
schema_version: skill-package.v1
triggers: ["测试协作"]
default_role: main
turn_handler: collaboration
roles:
  main: {label: 大哥}
  expert: {label: 专家}
  worker: {label: 临时工}
flow:
  - id: requirement
    title: 需求分析
    role: expert
    accept_role: expert
    type: plan
    content: 澄清需求并固化规格
    exit: 输出规格
  - id: implement
    title: 实施
    role: worker
    accept_role: expert
    content: 按规格实施
    exit: 输出结果
final_accept:
  role: expert
  exit: 全部通过
---

# 测试技能

> 阶段流引擎测试技能说明

## 停靠与推进

继续

## 角色与验收规则

规则
"""


class _FakeMemory:
    def __init__(self):
        self.messages = []

    def add_message(self, conv_id, role, content, **kw):
        self.messages.append({"conv_id": conv_id, "role": role,
                              "content": content, "kw": kw})


class _FakeCtx:
    def __init__(self):
        self.memory = _FakeMemory()
        self.config = {}
        self.conv_id = "conv_T"
        self.websocket = None


class _FakeState:
    def __init__(self):
        self._turn_t0 = None
        self.cost_total = 0.0
        self.tokens_by_role = {}
        self.turn_done = False


class _FakeInst:
    def __init__(self, slots=None):
        self.instance_id = "inst_T"
        self.slots = dict(slots or {})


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
        return self.arbiter._inst


class _FakeSvc:
    def __init__(self, inst):
        self.runtime = _FakeRuntime(inst)


class _FakeDef:
    name = "测试协作"
    triggers = ("测试协作",)

    def __init__(self, pkg_dir):
        self.package_dir = str(pkg_dir)
        self.final_accept = None


@pytest.fixture
def env(tmp_path, monkeypatch):
    pkg = tmp_path / "test-skill"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_MD, encoding="utf-8")
    inst = _FakeInst()
    svc = _FakeSvc(inst)
    monkeypatch.setattr("backend.skill_engine.service.get_skill_service",
                        lambda: svc)
    calls = []

    async def fake_run_stage(state, ctx, definition, stage, history, body,
                             user_input, exec_role="", position="",
                             context_block="", temp_dir=""):
        calls.append({"stage": stage.id, "history": [dict(h) for h in history],
                      "body": body, "user_input": user_input,
                      "accept_role": stage.accept_role, "exec_role": exec_role,
                      "position": position, "context_block": context_block,
                      "temp_dir": temp_dir})
        return {"text": f"{stage.id} 的结果输出", "reasoning": "思考内容"}

    async def fake_run_acceptance(state, ctx, definition, stage, body, text):
        return {"text": "verdict: pass\n验收通过，证据充分", "reasoning": "验收思考"}

    final_calls = []

    async def fake_run_final_acceptance(state, ctx, definition, body,
                                        final_exit, history, exec_role="",
                                        stages=None, acceptances=None):
        final_calls.append({"stages": stages, "acceptances": acceptances})
        return {"text": "verdict: pass\n任务验收通过", "reasoning": "验收思考"}

    monkeypatch.setattr(F, "_run_stage", fake_run_stage)
    monkeypatch.setattr(F, "_run_acceptance", fake_run_acceptance)
    monkeypatch.setattr(F, "_run_final_acceptance", fake_run_final_acceptance)
    ctx = _FakeCtx()
    state = _FakeState()
    events = []

    async def emit_fn(ev):
        events.append(ev)

    return {"svc": svc, "inst": inst, "calls": calls, "ctx": ctx,
            "state": state, "events": events, "emit_fn": emit_fn,
            "def": _FakeDef(pkg), "tmp": tmp_path, "final_calls": final_calls}


def test_parse_flow_fields_and_defaults(tmp_path):
    pkg = tmp_path / "p"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_MD, encoding="utf-8")
    stages, body, err = F.parse_flow(_FakeDef(pkg))
    assert err == ""
    assert [s.id for s in stages] == ["requirement", "implement"]
    s0, s1 = stages
    assert (s0.role, s0.stage_type, s0.accept_role) == ("expert", "plan", "expert")
    assert (s1.role, s1.stage_type, s1.accept_role) == ("worker", "task", "expert")
    assert (s0.accept, s1.accept) == (False, True)
    assert "测试技能说明" in body


def test_parse_flow_error_without_flow(tmp_path):
    pkg = tmp_path / "p"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text("---\nschema_version: skill-package.v1\n---\n正文",
                                  encoding="utf-8")
    stages, body, err = F.parse_flow(_FakeDef(pkg))
    assert stages == [] and err


def test_execution_toolset_full_and_acceptance_toolset_readonly():
    from backend.tools.base import strip_tool_prefix

    exec_names = {strip_tool_prefix(s["function"]["name"]) for s in F._tool_schemas()}
    acc_names = {strip_tool_prefix(s["function"]["name"]) for s in F._acceptance_schemas()}
    assert {"apply_patch", "command"} <= exec_names
    assert "apply_patch" not in acc_names and "command" not in acc_names
    assert {"file_read", "grep"} <= acc_names


def test_system_prompt_contains_stage_and_history(env):
    stage = F.StageSpec(id="s", title="标题", role="expert", stage_type="plan",
                        accept_role="expert", content="阶段内容", exit="结束要求")
    history = [{"stage_id": "prev", "stage_title": "前序", "text": "前序结果"},
               {"stage_id": "s", "stage_title": "标题", "text": "上一轮输出"}]
    p = F._system_prompt(env["def"], "技能正文", stage, history)
    assert "阶段内容" in p and "结束要求" in p and "技能正文" in p
    assert "前序结果" in p and "上一轮输出" in p
    assert "阶段汇报" in p and "expert" in p


def test_first_turn_without_payload_runs_stage0_ask(env):
    out = _run(F.run_flow_turn("conv_T", "测试协作", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["handled"] is True and out["stage"] == "requirement"
    assert "需求" in env["calls"][0]["user_input"]
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["await_type"] == "stage"
    assert saved["flow_state"]["awaiting"] is True
    assert all(m["kw"].get("speaker") != "system"
               for m in env["ctx"].memory.messages)


def test_first_turn_with_payload_runs_stage0(env):
    out = _run(F.run_flow_turn("conv_T", "/测试协作 优化前端分页",
                               env["emit_fn"], env["state"], env["ctx"],
                               env["def"]))
    assert out["handled"] is True and out["stage"] == "requirement"
    assert out["acceptance"] == "skipped" and out["awaiting_confirm"] is True
    assert [c["stage"] for c in env["calls"]] == ["requirement"]
    assert env["calls"][0]["user_input"] == "优化前端分页"
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["await_type"] == "stage"
    assert saved["flow_state"]["awaiting"] is True
    all_text = "\n".join(m["content"] for m in env["ctx"].memory.messages)
    assert "共 2 个阶段" not in all_text
    assert "输入意见将按意见重跑当前阶段" not in all_text
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["acceptances"] == []


def test_done_events_carry_speaker(env):
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = [e for e in env["events"] if e["type"] == "done"]
    assert dones[0]["speaker"] == "expert"
    assert dones[0]["content"] == "requirement 的结果输出"
    assert len(dones) == 1


def test_stopped_error_done_speaker_follows_body_source(env, monkeypatch):
    def _last_dones(n_before):
        return [e for e in env["events"][n_before:] if e["type"] == "done"]

    async def stopped_with_text(state, ctx, definition, stage, history, body,
                                user_input, exec_role="", position="",
                                context_block="", temp_dir=""):
        return {"text": "阶段中断前的输出", "reasoning": "", "stopped": True}

    monkeypatch.setattr(F, "_run_stage", stopped_with_text)
    n0 = len(env["events"])
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = _last_dones(n0)
    assert len(dones) == 1 and dones[0]["speaker"] == "expert"
    assert dones[0]["content"] == "阶段中断前的输出"

    async def stopped_no_text(state, ctx, definition, stage, history, body,
                              user_input, exec_role="", position="",
                              context_block="", temp_dir=""):
        return {"text": "", "reasoning": "", "stopped": True}

    monkeypatch.setattr(F, "_run_stage", stopped_no_text)
    n0 = len(env["events"])
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = _last_dones(n0)
    assert len(dones) == 1 and dones[0]["speaker"] == "system"
    assert dones[0]["content"] == ""

    async def error_with_text(state, ctx, definition, stage, history, body,
                              user_input, exec_role="", position="",
                              context_block="", temp_dir=""):
        return {"text": "失败前的部分输出", "reasoning": "", "error": "boom"}

    monkeypatch.setattr(F, "_run_stage", error_with_text)
    n0 = len(env["events"])
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = _last_dones(n0)
    assert len(dones) == 1 and dones[0]["speaker"] == "expert"
    assert dones[0]["content"] == "失败前的部分输出"

    async def error_no_text(state, ctx, definition, stage, history, body,
                            user_input, exec_role="", position="",
                            context_block="", temp_dir=""):
        return {"text": "", "reasoning": "", "error": "boom"}

    monkeypatch.setattr(F, "_run_stage", error_no_text)
    n0 = len(env["events"])
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = _last_dones(n0)
    assert len(dones) == 1 and dones[0]["speaker"] == "system"
    assert "执行失败" in dones[0]["content"]

    async def raise_stage(state, ctx, definition, stage, history, body,
                          user_input, exec_role="", position="",
                          context_block="", temp_dir=""):
        raise RuntimeError("stage crashed")

    monkeypatch.setattr(F, "_run_stage", raise_stage)
    n0 = len(env["events"])
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    dones = _last_dones(n0)
    assert len(dones) == 1 and dones[0]["speaker"] == "system"


def test_stage_role_pushed_and_restored(env):
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    role_events = [e for e in env["events"] if e["type"] == "collaborators_changed"]
    assert role_events[0]["active_role"] == "expert"
    assert role_events[-1]["active_role"] is None
    assert env["state"].active_role == "main"


def test_role_state_persisted_via_store(env):
    saved = []

    class _Store:
        def save(self, state):
            saved.append(state.active_role)

    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"], store=_Store()))
    assert "expert" in saved
    assert saved[-1] == "main"


def test_plan_stage_accept_true_runs_acceptance(env):
    pkg = env["tmp"] / "ap"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(
        _MD.replace("    content: 澄清需求并固化规格\n",
                    "    content: 澄清需求并固化规格\n    accept: true\n"),
        encoding="utf-8")
    out = _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                               env["state"], env["ctx"], _FakeDef(pkg)))
    assert out["acceptance"] == "pass"
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["acceptances"][-1]["stage_id"] == "requirement"


def test_task_stage_accept_false_skips(env, monkeypatch):
    acc_calls = []

    async def fake_acc(state, ctx, definition, stage, body, text):
        acc_calls.append(stage.id)
        return {"text": "verdict: pass\nok", "reasoning": ""}

    monkeypatch.setattr(F, "_run_acceptance", fake_acc)
    pkg = env["tmp"] / "np2"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(
        _MD.replace("    content: 按规格实施\n",
                    "    content: 按规格实施\n    accept: false\n"),
        encoding="utf-8")
    slots = {"flow_state": {"stage_index": 0, "awaiting": True,
                            "await_type": "stage",
                            "history": [{"stage_id": "requirement",
                                         "stage_title": "需求分析",
                                         "text": "规格已完成"}],
                            "acceptances": [{"stage_id": "requirement",
                                             "verdict": "skipped", "text": ""}]}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], _FakeDef(pkg)))
    assert out["stage"] == "implement" and out["acceptance"] == "skipped"
    assert acc_calls == []
    last = env["ctx"].memory.messages[-1]
    assert last["content"] == "implement 的结果输出"
    assert all(m["kw"].get("speaker") != "system"
               for m in env["ctx"].memory.messages)


def test_stage_park_has_no_engine_message(env):
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    speakers = [m["kw"].get("speaker") for m in env["ctx"].memory.messages]
    assert speakers == ["expert"]
    dones = [e for e in env["events"] if e["type"] == "done"]
    assert len(dones) == 1 and dones[0]["speaker"] == "expert"


def test_at_role_overrides_exec_role(env):
    _run(F.run_flow_turn("conv_T", "@worker /测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    assert env["calls"][0]["exec_role"] == "worker"
    stage_msg = next(m for m in env["ctx"].memory.messages
                     if m["content"] == "requirement 的结果输出")
    assert stage_msg["kw"]["speaker"] == "worker"


def test_verdict_defaults_to_fail():
    assert F._verdict("输出里没有结论行") == "fail"
    assert F._verdict("verdict: pass\n证据充分") == "pass"


def test_legacy_startup_state_still_awaits_confirm(env):
    slots = {"flow_state": {"stage_index": 0, "awaiting": True,
                            "await_type": "startup", "history": [],
                            "acceptances": [], "pending_input": "需求A"}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["stage"] == "requirement" and out["acceptance"] == "skipped"
    assert env["calls"][0]["stage"] == "requirement"
    assert env["calls"][0]["accept_role"] == "expert"
    assert env["calls"][0]["user_input"] == "需求A"


def test_legacy_startup_without_requirement_runs_ask(env):
    slots = {"flow_state": {"stage_index": 0, "awaiting": True,
                            "await_type": "startup", "history": [],
                            "acceptances": [], "pending_input": ""}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["stage"] == "requirement"
    assert "需求" in env["calls"][0]["user_input"]


def test_confirm_after_stage0_advances_to_next_stage(env):
    slots = {"flow_state": {"stage_index": 0, "awaiting": True,
                            "await_type": "stage",
                            "history": [{"stage_id": "requirement",
                                         "stage_title": "需求分析",
                                         "text": "规格已完成"}],
                            "acceptances": [{"stage_id": "requirement",
                                             "verdict": "pass", "text": "ok"}]}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["stage"] == "implement"
    assert out["acceptance"] == "pass"
    assert [c["stage"] for c in env["calls"]] == ["implement"]
    assert env["calls"][-1]["accept_role"] == "expert"
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["awaiting"] is True
    assert saved["flow_state"]["await_type"] == "stage"
    assert saved["flow_state"]["acceptances"][-1]["verdict"] == "pass"
    last = env["ctx"].memory.messages[-1]
    assert last["content"] == "implement 的结果输出"
    assert last["kw"]["speaker"] == "worker"


def test_feedback_reruns_same_stage(env):
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    inst = _FakeInst(env["svc"].runtime.saved[-1][1])
    env["svc"].runtime.arbiter._inst = inst
    out = _run(F.run_flow_turn("conv_T", "把范围改成X", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["stage"] == "requirement"
    assert "把范围改成X" in env["calls"][-1]["user_input"]
    assert env["calls"][-1]["history"][-1]["stage_id"] == "requirement"


def test_last_stage_confirm_triggers_final_acceptance(env):
    class _FA:
        role = "expert"
        exit = "全部通过"

    env["def"].final_accept = _FA()
    slots = {"flow_state": {"stage_index": 1, "awaiting": True,
                            "await_type": "stage",
                            "history": [
                                {"stage_id": "requirement",
                                 "stage_title": "需求分析", "text": "规格已完成"},
                                {"stage_id": "implement",
                                 "stage_title": "实施", "text": "实施已完成"}],
                            "acceptances": [{"stage_id": "implement",
                                             "verdict": "pass", "text": "ok"}]}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["handled"] is True and out.get("final_accepted") is True
    assert env["svc"].runtime.arbiter.released == [("conv_T", "flow_completed")]
    done = [e for e in env["events"] if e["type"] == "done"]
    assert len(done) == 1 and done[0]["speaker"] == "expert"
    assert "任务验收通过" in done[0]["content"]
    assert env["final_calls"][-1]["stages"] is not None
    assert env["final_calls"][-1]["acceptances"] is not None


def test_pause_false_stage_auto_continues(env):
    pkg = env["tmp"] / "np"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(
        _MD.replace("    type: plan\n", "    type: plan\n    pause: false\n"),
        encoding="utf-8")
    definition = _FakeDef(pkg)
    out = _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                               env["state"], env["ctx"], definition))
    assert out["handled"] is True and out["stage"] == "implement"
    assert out["awaiting_confirm"] is True
    assert [c["stage"] for c in env["calls"]] == ["requirement", "implement"]
    assert "继续执行下一阶段" in env["calls"][1]["user_input"]


def test_stage_prompt_contains_position_and_context(env):
    stage = F.StageSpec(id="s", title="标题", role="expert", stage_type="plan",
                        accept_role="expert", content="阶段内容", exit="结束要求")
    p = F._system_prompt(env["def"], "技能正文", stage, [],
                         position="上一阶段：开始；当前阶段：第 1/2 个「标题」；下一阶段：结束",
                         context_block="会话上下文（最近消息）：\nuser: 需求X",
                         exec_role="worker")
    assert "上一阶段：开始" in p and "下一阶段：结束" in p
    assert "会话上下文" in p and "需求X" in p
    assert "worker" in p
    assert "陈述本阶段任务内容" in p


def test_role_switch_pushed_before_first_done(env):
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    switches = [e for e in env["events"] if e["type"] == "role_switch"]
    assert len(switches) == 1 and switches[0]["role"] == "expert"
    first_done = next(i for i, e in enumerate(env["events"]) if e["type"] == "done")
    assert env["events"].index(switches[0]) < first_done


def test_role_switch_pushed_once_in_chained_turn(env):
    pkg = env["tmp"] / "np2"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(
        _MD.replace("    type: plan\n", "    type: plan\n    pause: false\n"),
        encoding="utf-8")
    definition = _FakeDef(pkg)
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], definition))
    switches = [e for e in env["events"] if e["type"] == "role_switch"]
    assert [s["role"] for s in switches] == ["expert"]


def test_final_acceptance_report_as_final_role(env):
    class _FA:
        role = "expert"
        exit = "全部通过"

    env["def"].final_accept = _FA()
    slots = {"flow_state": {"stage_index": 1, "awaiting": True,
                            "await_type": "stage",
                            "history": [
                                {"stage_id": "requirement",
                                 "stage_title": "需求分析", "text": "规格已完成"},
                                {"stage_id": "implement",
                                 "stage_title": "实施", "text": "实施已完成"}],
                            "acceptances": [{"stage_id": "implement",
                                             "verdict": "pass", "text": "ok"}]}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out.get("final_accepted") is True
    switches = [e for e in env["events"] if e["type"] == "role_switch"]
    assert [s["role"] for s in switches] == ["expert"]
    dones = [e for e in env["events"] if e["type"] == "done"]
    assert dones and all(e["speaker"] == "expert" for e in dones)


def test_final_acceptance_fail_report_as_role(env, monkeypatch):
    class _FA:
        role = "expert"
        exit = "全部通过"

    env["def"].final_accept = _FA()

    async def fail_final(state, ctx, definition, body, final_exit, history,
                         exec_role="", stages=None, acceptances=None):
        return {"text": "verdict: fail\n总结缺少数据支撑", "reasoning": ""}

    monkeypatch.setattr(F, "_run_final_acceptance", fail_final)
    slots = {"flow_state": {"stage_index": 1, "awaiting": True,
                            "await_type": "stage",
                            "history": [
                                {"stage_id": "requirement",
                                 "stage_title": "需求分析", "text": "规格已完成"},
                                {"stage_id": "implement",
                                 "stage_title": "实施", "text": "实施已完成"}],
                            "acceptances": []}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out.get("final_accepted") is False and out["awaiting_confirm"] is True
    last = env["ctx"].memory.messages[-1]
    assert "总结缺少数据支撑" in last["content"]
    assert last["kw"]["speaker"] == "expert"


def test_finish_flow_silent_without_final_accept(env):
    slots = {"flow_state": {"stage_index": 1, "awaiting": True,
                            "await_type": "stage",
                            "history": [
                                {"stage_id": "requirement",
                                 "stage_title": "需求分析", "text": "规格已完成"},
                                {"stage_id": "implement",
                                 "stage_title": "实施", "text": "实施已完成"}],
                            "acceptances": []}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["handled"] is True and "final_accepted" not in out
    assert env["svc"].runtime.arbiter.released == [("conv_T", "flow_completed")]
    dones = [e for e in env["events"] if e["type"] == "done"]
    assert all(not (e.get("content") or "").strip() for e in dones)
    assert all(m["kw"].get("speaker") != "system"
               for m in env["ctx"].memory.messages)


def test_acceptance_runs_are_silent(monkeypatch):
    class _RC:
        reasoning_effort = None

    captured = {}

    async def fake_run_role_turn(state, ctx, rc, messages, tools, **kwargs):
        captured.update(kwargs)
        return {"text": "verdict: pass\nok", "reasoning": ""}

    monkeypatch.setattr("backend.orchestration.fsm.build_role_context",
                        lambda role, ctx: _RC())
    monkeypatch.setattr("backend.orchestration.role_runner.run_role_turn",
                        fake_run_role_turn)
    stage = F.StageSpec(id="s", title="标题", role="expert", stage_type="task",
                        accept_role="expert", content="内容", exit="要求")
    ctx = _FakeCtx()
    state = _FakeState()
    out = _run(F._run_acceptance(state, ctx, _FakeDef("."), stage, "正文", "产出"))
    assert out["text"].startswith("verdict: pass")
    assert captured.get("suppress_text_push") is True
    assert captured.get("suppress_reasoning_push") is True
    captured.clear()
    out = _run(F._run_final_acceptance(state, ctx, _FakeDef("."), "正文",
                                       "全部通过", [], exec_role="expert"))
    assert captured.get("suppress_text_push") is True
    assert captured.get("suppress_reasoning_push") is True


def test_final_prompt_includes_acceptance_arrangement(env):
    stages, body, _ = F.parse_flow(env["def"])
    p = F._final_acceptance_prompt(env["def"], body, "全部通过", stages=stages,
                                   acceptances=[{"stage_id": "implement",
                                                 "verdict": "pass"}])
    assert "- 「需求分析」：未安排阶段验收" in p
    assert "- 「实施」：已安排阶段验收，阶段验收结论：通过" in p
    assert "只对「已安排阶段验收」的阶段写明该阶段验收是否通过" in p
    assert "不得出现“验收”相关表述" in p
    assert "不计入用户可见正文" in p


def test_strip_verdict_line():
    assert F._strip_verdict_line("verdict: pass\n结论：通过") == "结论：通过"
    assert F._strip_verdict_line("VERDICT: FAIL\n问题清单") == "问题清单"
    assert F._strip_verdict_line("无结论行") == "无结论行"
    assert F._strip_verdict_line("") == ""


def test_final_report_persisted_without_verdict_line(env):
    class _FA:
        role = "expert"
        exit = "全部通过"

    env["def"].final_accept = _FA()
    out = _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["awaiting_confirm"] is True
    env["svc"].runtime.arbiter._inst = _FakeInst(env["svc"].runtime.saved[-1][1])
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out["awaiting_confirm"] is True
    env["svc"].runtime.arbiter._inst = _FakeInst(env["svc"].runtime.saved[-1][1])
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out.get("final_accepted") is True
    last = env["ctx"].memory.messages[-1]
    assert last["content"] == "任务验收通过"
    assert "verdict:" not in last["content"]
    saved = env["svc"].runtime.saved[-1][1]
    assert saved["flow_state"]["acceptances"][-1]["text"] == "任务验收通过"


_MD_CHAINED = """---
schema_version: skill-package.v1
triggers: ["测试协作"]
default_role: main
turn_handler: collaboration
roles:
  main: {label: 大哥}
  expert: {label: 专家}
  worker: {label: 临时工}
flow:
  - id: s1
    title: 阶段一
    role: expert
    accept_role: expert
    type: task
    pause: false
    content: c1
  - id: s2
    title: 阶段二
    role: worker
    accept_role: expert
    type: task
    accept: false
    pause: false
    content: c2
  - id: s3
    title: 阶段三
    role: worker
    accept_role: expert
    type: task
    pause: false
    content: c3
---
正文
"""


def test_chained_input_wording_by_acceptance(env):
    pkg = env["tmp"] / "chain"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(_MD_CHAINED, encoding="utf-8")
    out = _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                               env["state"], env["ctx"], _FakeDef(pkg)))
    assert [c["stage"] for c in env["calls"]] == ["s1", "s2", "s3"]
    assert out["awaiting_confirm"] is True
    assert "（验收通过）" in env["calls"][1]["user_input"]
    assert env["calls"][2]["user_input"] == "上一阶段「阶段二」已完成，继续执行下一阶段。"


def test_role_display_name_and_prompt_injection():
    stage = F.StageSpec(id="s", title="标题", role="expert", stage_type="plan",
                        accept_role="expert", content="内容", exit="要求")
    p = F._system_prompt(_FakeDef("."), "正文", stage, [], role_name="军师")
    assert "角色：军师" in p
    p2 = F._acceptance_prompt(_FakeDef("."), "正文", stage, role_name="军师")
    assert "验收角色：军师" in p2
    assert F._role_display_name({"roles": {"expert": {"name": "军师"}}}, "expert") == "军师"
    assert F._role_display_name({}, "expert") == "专家"
    assert F._role_display_name({"roles": {"expert": {"name": "  "}}}, "expert") == "专家"


def test_resolve_at_role_extra_names():
    names = {"军师": "expert"}
    assert resolve_at_role("@军师 上", names) == ("expert", "上")
    assert resolve_at_role("@专家 上", names) == ("expert", "上")
    assert resolve_at_role("@expert 上", names) == ("expert", "上")
    assert resolve_at_role("普通消息", names) == (None, "普通消息")


def test_parse_at_role_folds_names():
    nm = F._role_name_map({"roles": {"expert": {"name": "军师"}}})
    assert F._parse_at_role("@军师 开始", nm) == ("expert", "开始")
    assert F._parse_at_role("@大哥 开始", nm) == ("main", "开始")
    assert F._parse_at_role("@expert 开始", nm) == ("expert", "开始")
    assert F._parse_at_role("普通消息", nm) == (None, "普通消息")


def test_stage_temp_dir_created_and_purged_on_completion(env, tmp_path):
    ws = str(tmp_path / "ws")
    os.makedirs(ws)
    env["ctx"].workspace = ws
    _run(F.run_flow_turn("conv_T", "/测试协作 需求X", env["emit_fn"],
                         env["state"], env["ctx"], env["def"]))
    expected = os.path.join(ws, ".deepcollab", "temp", "inst_T", "requirement")
    assert os.path.normcase(env["calls"][-1]["temp_dir"]) == os.path.normcase(expected)
    assert os.path.isdir(expected)

    class _FA:
        role = "expert"
        exit = "全部通过"

    env["def"].final_accept = _FA()
    slots = {"flow_state": {"stage_index": 1, "awaiting": True,
                            "await_type": "stage",
                            "history": [
                                {"stage_id": "requirement",
                                 "stage_title": "需求分析", "text": "规格已完成"},
                                {"stage_id": "implement",
                                 "stage_title": "实施", "text": "实施已完成"}],
                            "acceptances": [{"stage_id": "implement",
                                             "verdict": "pass", "text": "ok"}]}}
    env["svc"].runtime.arbiter._inst = _FakeInst(slots)
    out = _run(F.run_flow_turn("conv_T", "继续", env["emit_fn"],
                               env["state"], env["ctx"], env["def"]))
    assert out.get("final_accepted") is True
    assert not os.path.exists(os.path.join(ws, ".deepcollab", "temp", "inst_T"))
