"""Skill Package Runtime v1 P1：角色/阶段/上下文解析校验与交接包提交校验（§4/§6）。"""

from __future__ import annotations

from backend.skill_engine.definition import (
    HandoffDef,
    RoleDef,
    SkillDefinition,
    StageDef,
    StateDef,
    TransitionDef,
)
from backend.skill_engine.handoff import validate_handoff_submission
from backend.skill_engine.roles import check_role, resolve_context, resolve_stage


def _def(roles=None, stages=None, states=None, handoffs=(),
         default_role="main", default_context="shared_main") -> SkillDefinition:
    states = states or {
        "s1": StateDef(name="s1", transitions=(TransitionDef(to="done"),)),
        "done": StateDef(name="done", final=True),
    }
    return SkillDefinition(
        skill_id="t", name="t", version="1.0", description="", initial="s1",
        states=states, roles=dict(roles or {}), stages=dict(stages or {}),
        handoffs=tuple(handoffs), default_role=default_role,
        default_context=default_context)


class TestResolveStage:
    def test_defaults_when_nothing_declared(self):
        r = resolve_stage(_def(), "s1")
        assert r.role == "main" and r.context == "shared_main"
        assert r.allow_main_context is True

    def test_declared_stage_used(self):
        d = _def(roles={"worker": RoleDef("worker")},
                 stages={"impl": StageDef("impl", role="worker", context="isolated")},
                 states={"s1": StateDef(name="s1", stage="impl",
                                        transitions=(TransitionDef(to="done"),)),
                         "done": StateDef(name="done", final=True)})
        r = resolve_stage(d, "s1")
        assert r.stage == "impl" and r.role == "worker" and r.context == "isolated"
        assert r.allow_main_context is False

    def test_state_name_as_stage(self):
        d = _def(stages={"s1": StageDef("s1", role="worker", context="isolated")})
        assert resolve_stage(d, "s1").role == "worker"

    def test_missing_context_never_inferred_isolated(self):
        d = _def(stages={"s1": StageDef("s1")})
        assert resolve_stage(d, "s1").context == "shared_main"


class TestCheckRole:
    def test_default_main_ok(self):
        ok, err = check_role(_def(), "s1", "main")
        assert ok and err == ""

    def test_undeclared_role_rejected(self):
        ok, err = check_role(_def(roles={"main": RoleDef("main")}), "s1", "ghost")
        assert not ok and err == "role_undeclared"

    def test_capability_check(self):
        d = _def(roles={"main": RoleDef("main", capabilities=["coordinate"]),
                        "worker": RoleDef("worker", capabilities=["execute"])},
                 stages={"s1": StageDef("s1", role="worker")})
        ok, err = check_role(d, "s1", "worker", capability="execute")
        assert ok and err == ""
        ok, err = check_role(d, "s1", "worker", capability="inspect")
        assert not ok and err == "capability_missing"

    def test_stage_role_mismatch(self):
        d = _def(roles={"main": RoleDef("main"), "worker": RoleDef("worker")},
                 stages={"s1": StageDef("s1", role="worker")})
        ok, err = check_role(d, "s1", "main")
        assert not ok and err == "stage_role_mismatch"


class TestResolveContext:
    def test_isolated_forbids_main_context(self):
        d = _def(stages={"s1": StageDef("s1", context="isolated")})
        c = resolve_context(d, "s1")
        assert c["context"] == "isolated" and c["allow_main_context"] is False

    def test_shared_allows_main_context(self):
        c = resolve_context(_def(), "s1")
        assert c["allow_main_context"] is True and c["fallback"] is False

    def test_nonwhitelist_falls_back_shared(self):
        d = SkillDefinition(
            skill_id="t", name="t", version="1.0", description="", initial="s1",
            states={"s1": StateDef(name="s1", final=True)},
            stages={"s1": StageDef("s1", context="bogus")})
        c = resolve_context(d, "s1")
        assert c["context"] == "shared_main" and c["fallback"] is True


class TestHandoffValidation:
    def _handoff_def(self) -> SkillDefinition:
        return _def(
            roles={"main": RoleDef("main"), "worker": RoleDef("worker")},
            stages={"s1": StageDef("s1", role="main")},
            handoffs=[HandoffDef(from_role="main", to_role="worker", stage="s1",
                                 type="implementation_handoff",
                                 required=("scope", "acceptance"))])

    def test_ok(self):
        ok, err, detail = validate_handoff_submission(
            self._handoff_def(), "s1", "implementation_handoff",
            {"scope": ["backend/"], "acceptance": "tests pass"}, "main")
        assert ok and err == "" and detail["to_role"] == "worker"

    def test_undeclared_type(self):
        ok, err, _ = validate_handoff_submission(
            self._handoff_def(), "s1", "ghost", {}, "main")
        assert not ok and err == "handoff_undeclared"

    def test_stage_mismatch(self):
        ok, err, _ = validate_handoff_submission(
            self._handoff_def(), "done", "implementation_handoff", {}, "main")
        assert not ok and err == "stage_mismatch"

    def test_from_role_mismatch(self):
        ok, err, _ = validate_handoff_submission(
            self._handoff_def(), "s1", "implementation_handoff", {}, "worker")
        assert not ok and err == "from_role_mismatch"

    def test_to_role_undeclared(self):
        d = _def(
            roles={"main": RoleDef("main")},
            stages={"s1": StageDef("s1", role="main")},
            handoffs=[HandoffDef(from_role="main", to_role="worker", stage="s1",
                                 type="t", required=())])
        ok, err, _ = validate_handoff_submission(d, "s1", "t", {}, "main")
        assert not ok and err == "to_role_undeclared"

    def test_required_missing(self):
        ok, err, detail = validate_handoff_submission(
            self._handoff_def(), "s1", "implementation_handoff",
            {"scope": ["x"]}, "main")
        assert not ok and err == "required_missing"
        assert detail["missing"] == ["acceptance"]
