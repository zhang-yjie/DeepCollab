"""阶段 5：技能定义文件 + 工具层测试（§4.5 工具集 + 最小技能注册推进）。"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3

import pytest

from backend.skill_engine.service import init_skill_service, reset_skill_service
from backend.tools import tool_registry
from backend.tools.base import ToolResult
from backend.tools.skill_tools import (SkillStartTool, SkillStatusTool,
                                        SkillTransitionTool, SkillConfirmTool,
                                        SkillAbortTool, register_skill_tools)


INTENT_VERIFY = {
    "id": "intent-verify",
    "name": "意图核实",
    "version": "1.0",
    "description": "最小意图核实技能（测试内联定义，不依赖仓库技能包）。",
    "slots": [
        {"name": "goal", "label": "目标", "type": "string", "required": True},
        {"name": "object", "label": "对象", "type": "string", "required": True},
        {"name": "constraint", "label": "约束", "type": "string", "required": False},
        {"name": "boundary", "label": "边界", "type": "string", "required": False},
    ],
    "initial": "collecting",
    "states": {
        "collecting": {
            "allowed_transitions": [
                {"to": "verifying", "guard": {
                    "all": [{"slot_present": "goal"}, {"slot_present": "object"}]}},
                {"to": "aborted", "guard": {"user_decision_equals": "abort"}},
            ],
        },
        "verifying": {
            "allowed_transitions": [
                {"to": "executing", "guard": {"user_decision_equals": "confirm"}, "risky": True},
                {"to": "collecting", "guard": {"user_decision_equals": "correct"}},
                {"to": "aborted", "guard": {"user_decision_equals": "abort"}},
            ],
        },
        "executing": {
            "allowed_transitions": [
                {"to": "done", "guard": {"tool_result_success": "execute"}},
            ],
        },
        "aborted": {"final": True},
        "done": {"final": True},
    },
}


def _write_skill(skills_dir) -> None:
    pkg = os.path.join(str(skills_dir), "intent-verify")
    os.makedirs(pkg, exist_ok=True)
    with open(os.path.join(pkg, "SKILL.md"), "w", encoding="utf-8") as f:
        f.write("# 意图核实\n\n最小意图核实技能（测试内联定义）。\n")
    with open(os.path.join(pkg, "workflow.json"), "w", encoding="utf-8") as f:
        json.dump(INTENT_VERIFY, f, ensure_ascii=False)


def _run(coro):
    """同步执行异步工具 execute（工具框架约定 async；测试环境无 pytest-asyncio）。"""
    return asyncio.run(coro)


@pytest.fixture
def skill_env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "tool_test.db"))
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    _write_skill(skills_dir)
    init_skill_service(conn=conn, root_dir=str(skills_dir),
                       user_dir=str(tmp_path / "user_skills"),
                       state_file=str(tmp_path / "skills_state.json"))
    yield conn
    reset_skill_service()
    conn.close()


def _start(skill_env, conv="C1"):
    r = _run(SkillStartTool().execute(skill_id="intent-verify",
                                      slots={"goal": "g", "object": "o"},
                                      conversation_id=conv))
    assert r.success, r.message
    return r.data


class TestTools:
    def test_tools_registered_read_permission(self, skill_env):
        for name in ("skill_start", "skill_status", "skill_transition",
                     "skill_confirm", "skill_abort"):
            t = tool_registry.get(name)
            assert t is not None, f"{name} 未注册"
            assert "read" in t.permissions
            assert "write" not in t.permissions

    def test_real_json_registered(self, skill_env):
        from backend.skill_engine.service import get_skill_service
        svc = get_skill_service()
        d = svc.registry.get("intent-verify")
        assert d is not None and d.definition_version == "v1.0"
        assert svc.registry.errors() == {}

    def test_full_flow_via_tools(self, skill_env):
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="verifying"))
        assert r.success and r.data["state"] == "verifying"
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="executing",
                                               user_decision="confirm"))
        assert not r.success and r.data.get("confirmation_required") is True
        r = _run(SkillConfirmTool().execute(instance_id=inst_id, decision="approved"))
        assert r.success and r.data["state"] == "executing"
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="done",
                                               payload={"tool_result": {"execute": True}}))
        assert r.success and r.data["status"] == "done"
        st = _run(SkillStatusTool().execute(conversation_id="C1"))
        assert st.success and st.data["active"] is False

    def test_unknown_skill_fails_closed(self, skill_env):
        r = _run(SkillStartTool().execute(skill_id="no-such-skill", conversation_id="C2"))
        assert not r.success
        st = _run(SkillStatusTool().execute(conversation_id="C2"))
        assert st.success and st.data["active"] is False
        # 其他对话不受影响
        data = _start(skill_env, conv="C3")
        assert data["skill_id"] == "intent-verify"

    def test_illegal_and_guard_rejected(self, skill_env):
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="done"))
        assert not r.success and r.data["error"] == "illegal_transition"
        r2 = _run(SkillTransitionTool().execute(instance_id=inst_id, to="aborted"))
        assert not r2.success and r2.data["error"] == "guard_failed"
        st = _run(SkillStatusTool().execute(conversation_id="C1"))
        assert st.data["state"] == "collecting"

    def test_abort_terminal_and_audit(self, skill_env):
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillAbortTool().execute(instance_id=inst_id, reason="用户中止"))
        assert r.success and r.data["status"] == "aborted"
        from backend.skill_engine.service import get_skill_service
        events = get_skill_service().repository.list_events(inst_id)
        assert any(e["guard_result"] == "aborted" for e in events)
        r2 = _run(SkillAbortTool().execute(instance_id=inst_id))
        assert not r2.success and r2.data["error"] == "already_terminal"


def _capture_emit(monkeypatch):
    import backend.tools.skill_tools as st
    events: list[dict] = []

    async def fake_emit(ws, payload, conv_id=None):
        events.append(payload)

    monkeypatch.setattr(st, "emit", fake_emit)
    return events


class TestTerminalNotice:
    def test_transition_to_done_emits_notice(self, skill_env, monkeypatch):
        events = _capture_emit(monkeypatch)
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="verifying"))
        assert r.success, r.message
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="executing",
                                               user_decision="confirm"))
        assert not r.success and r.data.get("confirmation_required") is True
        r = _run(SkillConfirmTool().execute(instance_id=inst_id, decision="approved"))
        assert r.success and r.data["state"] == "executing"
        r = _run(SkillTransitionTool().execute(
            instance_id=inst_id, to="done", payload={"tool_result": {"execute": True}}))
        assert r.success and r.data["status"] == "done"
        assert len(events) == 1
        ev = events[0]
        assert ev["type"] == "assistant_message"
        assert ev["conversation_id"] == "C1"
        assert "流程已结束" in ev["content"]
        from backend.skill_engine.service import get_skill_service
        name = get_skill_service().registry.get("intent-verify").name
        assert name in ev["content"]

    def test_intermediate_transition_no_notice(self, skill_env, monkeypatch):
        events = _capture_emit(monkeypatch)
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="verifying"))
        assert r.success and r.data["status"] == "active"
        assert events == []

    def test_confirm_to_non_terminal_no_notice(self, skill_env, monkeypatch):
        events = _capture_emit(monkeypatch)
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="verifying"))
        assert r.success, r.message
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="executing",
                                               user_decision="confirm"))
        assert not r.success and r.data.get("confirmation_required") is True
        r2 = _run(SkillConfirmTool().execute(instance_id=inst_id, decision="approved"))
        assert r2.success and r2.data["state"] == "executing"
        assert events == []

    def test_abort_emits_notice(self, skill_env, monkeypatch):
        events = _capture_emit(monkeypatch)
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillAbortTool().execute(instance_id=inst_id, reason="用户中止"))
        assert r.success and r.data["status"] == "aborted"
        assert len(events) == 1
        assert events[0]["type"] == "assistant_message"
        assert "已中止" in events[0]["content"]

    def test_failed_transition_no_notice(self, skill_env, monkeypatch):
        events = _capture_emit(monkeypatch)
        data = _start(skill_env)
        inst_id = data["instance_id"]
        r = _run(SkillTransitionTool().execute(instance_id=inst_id, to="done"))
        assert not r.success
        assert events == []
