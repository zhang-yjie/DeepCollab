"""阶段 5：聊天轮次仲裁与工具门禁（Solo 隔离 / 失败关闭 / 空闲安全点）。"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from backend.skill_engine import SkillRegistry, SkillRepository, SkillArbiter, SkillRuntime
from backend.skill_engine.routing import route_chat_turn
from backend.skill_engine.service import init_skill_service, reset_skill_service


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


class _FakeArbiter:
    def __init__(self, active=None, raise_on_route=False):
        self._active = active
        self._raise = raise_on_route

    def route(self, conv_id):
        if self._raise:
            raise RuntimeError("skill runtime boom")
        return "skill" if self._active is not None else "solo"

    def active_instance(self, conv_id):
        return self._active


@pytest.fixture
def service_env(tmp_path):
    conn = sqlite3.connect(str(tmp_path / "routing.db"))
    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()
    _write_skill(skills_dir)
    init_skill_service(conn=conn, root_dir=str(skills_dir),
                       user_dir=str(tmp_path / "user_skills"),
                       state_file=str(tmp_path / "skills_state.json"))
    conn2 = conn
    yield {"conn": conn2, "skills_dir": str(skills_dir)}
    reset_skill_service()
    conn.close()


class TestRouting:
    def test_solo_when_no_active(self, service_env):
        r = route_chat_turn("conv_X")
        assert r == {"mode": "solo"}
        from backend.skill_engine.service import get_skill_service
        svc = get_skill_service()
        assert svc.repository.get_active_by_conv("conv_X") is None  # 无静默激活

    def test_skill_mode_when_active(self, service_env):
        svc = None
        from backend.skill_engine.service import get_skill_service
        svc = get_skill_service()
        svc.runtime.start("conv_A", "intent-verify", {"goal": "g", "object": "o"})
        r = route_chat_turn("conv_A")
        assert r["mode"] == "skill"
        assert r["skill_id"] == "intent-verify"
        # 其他会话仍 solo
        assert route_chat_turn("conv_B") == {"mode": "solo"}

    def test_invalid_definition_fails_closed(self, service_env, tmp_path):
        bad_dir = tmp_path / "skills_bad"
        bad_dir.mkdir()
        _write_skill(bad_dir)
        (bad_dir / "bad.json").write_text(
            '{"id":"bad","name":"坏","version":"1.0","initial":"nope",'
            '"states":{"a":{"allowed_transitions":[{"to":"ghost"}]},"b":{"final":true}}}',
            encoding="utf-8")
        reg = SkillRegistry(str(bad_dir))
        errors = reg.load()
        assert "bad" in errors and reg.get("bad") is None
        assert reg.get("intent-verify") is not None  # 其他技能不受影响

    def test_skill_failure_does_not_block_solo(self, service_env):
        from backend.skill_engine.service import get_skill_service
        svc = get_skill_service()
        rt = svc.runtime
        rt.arbiter = _FakeArbiter(active=None, raise_on_route=True)  # type: ignore[assignment]
        r = route_chat_turn("conv_C", service=svc)
        assert r["mode"] == "solo"  # 失败关闭，不抛异常

    def test_service_unavailable_returns_solo(self):
        reset_skill_service()
        r = route_chat_turn("conv_D")
        assert r["mode"] == "solo"


def test_release_blocked_during_pending_confirmation(service_env):
    from backend.skill_engine.service import get_skill_service
    svc = get_skill_service()
    inst = svc.runtime.start("conv_P", "intent-verify", {"goal": "g", "object": "o"})
    svc.runtime.transition(inst.instance_id, "e1", "verifying")
    svc.runtime.transition(inst.instance_id, "e2", "executing",
                           user_decision="confirm")
    assert svc.runtime.arbiter.active_instance("conv_P").status == "transition_pending"
    assert svc.runtime.arbiter.release("conv_P") is False
    svc.runtime.confirm(inst.instance_id, "e3", "approved")
    assert svc.runtime.arbiter.release("conv_P") is True
    assert route_chat_turn("conv_P", service=svc)["mode"] == "solo"
