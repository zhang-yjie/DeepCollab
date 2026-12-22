"""skill_create 结构化创建用户技能包测试：语义字段 → 宿主落盘 → 校验 → 注册。

覆盖：合法创建（状态机/普通）、拒绝覆盖、非法定义不残留、非法 ID、
内置同 ID 冲突、创建后 reload 仍可加载、触发词冲突警告、工具层执行、
包内契约校验（guard 引用的工具结果键/决策名必须在 SKILL.md 正文声明）。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from backend.skill_engine.service import init_skill_service, reset_skill_service
from backend.tools.skill_tools import SkillCreateTool


def _workflow() -> dict:
    return {
        "initial": "s0",
        "states": {
            "s0": {"allowed_transitions": [{"to": "done"}]},
            "done": {"final": True},
        },
    }


def _payload(skill_id: str = "my-skill", **overrides) -> dict:
    payload = {
        "skill_id": skill_id,
        "name": "我的技能",
        "description": "一句话描述",
        "instructions": "# 何时启动\n\n按步骤执行。",
        "workflow": _workflow(),
        "triggers": ["开始我的技能"],
    }
    payload.update(overrides)
    return payload


@pytest.fixture
def env(tmp_path):
    builtin = tmp_path / "builtin_skills"
    user = tmp_path / "user_skills"
    builtin.mkdir()
    user.mkdir()
    pkg = builtin / "b-sm"
    pkg.mkdir()
    (pkg / "SKILL.md").write_text("# 内置\nversion: 1.0\n> 内置描述\n", encoding="utf-8")
    (pkg / "workflow.json").write_text(
        json.dumps({"id": "b-sm", "name": "内置", "version": "1.0",
                    "initial": "s0",
                    "states": {"s0": {"allowed_transitions": [{"to": "done"}]},
                               "done": {"final": True}}}),
        encoding="utf-8")
    conn = sqlite3.connect(str(tmp_path / "create.db"))
    svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                             state_file=str(tmp_path / "skills_state.json"))
    yield svc, user
    reset_skill_service()
    conn.close()


class TestCreateSuccess:
    def test_state_machine_created_and_registered(self, env):
        svc, user = env
        r = svc.create_user_skill(_payload())
        assert r["ok"] is True, r
        assert r["kind"] == "state_machine"
        pkg = user / "my-skill"
        assert (pkg / "SKILL.md").is_file()
        assert (pkg / "workflow.json").is_file()
        d = svc.registry.get("my-skill")
        assert d is not None
        assert d.name == "我的技能"
        assert d.description == "一句话描述"
        assert d.triggers == ("开始我的技能",)
        assert svc.registry.origin("my-skill") == "user"
        wf = json.loads((pkg / "workflow.json").read_text(encoding="utf-8"))
        assert wf["id"] == "my-skill"
        assert wf["name"] == "我的技能"

    def test_normal_skill_without_workflow(self, env):
        svc, user = env
        r = svc.create_user_skill(_payload(workflow=None))
        assert r["ok"] is True, r
        assert r["kind"] == "normal"
        assert not (user / "my-skill" / "workflow.json").exists()

    def test_reload_after_create_still_loaded(self, env):
        svc, _ = env
        assert svc.create_user_skill(_payload())["ok"] is True
        reload_r = svc.reload()
        assert reload_r["errors"].get("my-skill") is None
        assert svc.registry.get("my-skill") is not None

    def test_trigger_conflict_warning(self, env):
        svc, _ = env
        assert svc.create_user_skill(_payload(skill_id="skill-a"))["ok"] is True
        r = svc.create_user_skill(_payload(skill_id="skill-b"))
        assert r["ok"] is True
        assert r["warnings"] == [{"trigger": "开始我的技能",
                                  "skills": ["skill-a", "skill-b"]}]


class TestCreateRejects:
    def test_reject_multiple_triggers(self, env):
        svc, _ = env
        r = svc.create_user_skill(_payload(triggers=["/a", "/b"]))
        assert r["ok"] is False and r["error"] == "invalid_triggers"
        assert svc.registry.get("my-skill") is None

    def test_reject_overwrite_existing_package(self, env):
        svc, user = env
        assert svc.create_user_skill(_payload())["ok"] is True
        wf_path = user / "my-skill" / "workflow.json"
        before = wf_path.read_text(encoding="utf-8")
        r = svc.create_user_skill(_payload(name="另一个名字"))
        assert r["ok"] is False and r["error"] == "already_exists"
        assert wf_path.read_text(encoding="utf-8") == before

    def test_reject_invalid_definition_no_residue(self, env):
        svc, user = env
        bad = _payload(workflow={
            "initial": "s0",
            "states": {"s0": {"allowed_transitions": [
                {"to": "done", "guard": {"bogus_op": True}}]},
                "done": {"final": True}},
        })
        r = svc.create_user_skill(bad)
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert any("bogus_op" in e for e in r["errors"])
        assert not (user / "my-skill").exists()

    def test_reject_missing_final_state_no_residue(self, env):
        svc, user = env
        bad = _payload(workflow={
            "initial": "s0",
            "states": {"s0": {"allowed_transitions": [{"to": "s1"}]},
                       "s1": {"allowed_transitions": [{"to": "s0"}]}},
        })
        r = svc.create_user_skill(bad)
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert not (user / "my-skill").exists()

    def test_reject_cross_meta_violation(self, env):
        svc, user = env
        bad = _payload(workflow={
            "initial": "s0",
            "states": {"s0": {"allowed_transitions": [{"to": "done"}]},
                       "done": {"final": True}},
            "handoffs": [{"from": "ghost", "to": "main", "stage": "s0",
                          "type": "delegate", "required": []}],
        })
        r = svc.create_user_skill(bad)
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert not (user / "my-skill").exists()

    @pytest.mark.parametrize("bad_id", ["Bad-ID", "1abc", "../evil", "a b", "x" * 65])
    def test_reject_invalid_skill_id(self, env, bad_id):
        svc, user = env
        r = svc.create_user_skill(_payload(skill_id=bad_id))
        assert r["ok"] is False and r["error"] == "invalid_skill_id"
        assert not (user / bad_id).exists()

    def test_reject_builtin_id_conflict(self, env):
        svc, _ = env
        r = svc.create_user_skill(_payload(skill_id="b-sm"))
        assert r["ok"] is False and r["error"] == "already_exists"

    def test_reject_missing_required_fields(self, env):
        svc, _ = env
        for field in ("name", "description", "instructions"):
            payload = _payload()
            payload[field] = ""
            r = svc.create_user_skill(payload)
            assert r["ok"] is False and r["error"] == "missing_field", field


class TestContractValidation:
    """包内契约校验：workflow guard 引用的键/决策名必须在 SKILL.md 正文声明。"""

    @staticmethod
    def _wf_with_guards() -> dict:
        return {
            "initial": "s0",
            "states": {
                "s0": {"allowed_transitions": [
                    {"to": "s1", "guard": {"tool_result_success": "analyze"}}]},
                "s1": {"allowed_transitions": [
                    {"to": "done", "guard": {"user_decision_equals": "confirm"}}]},
                "done": {"final": True},
            },
        }

    def test_reject_undeclared_tool_result_key(self, env):
        svc, user = env
        r = svc.create_user_skill(_payload(workflow=self._wf_with_guards()))
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert any("tool_result.analyze" in e for e in r["errors"])
        assert not (user / "my-skill").exists()

    def test_reject_undeclared_user_decision(self, env):
        svc, user = env
        wf = {"initial": "s0",
              "states": {"s0": {"allowed_transitions": [
                  {"to": "done", "guard": {"user_decision_equals": "confirm"}}]},
                  "done": {"final": True}}}
        r = svc.create_user_skill(_payload(workflow=wf))
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert any("confirm" in e for e in r["errors"])
        assert not (user / "my-skill").exists()

    def test_reject_lists_all_missing_declarations(self, env):
        svc, _ = env
        r = svc.create_user_skill(_payload(workflow=self._wf_with_guards()))
        assert r["ok"] is False
        assert any("tool_result.analyze" in e for e in r["errors"])
        assert any("confirm" in e for e in r["errors"])

    def test_declared_keys_and_decisions_pass(self, env):
        svc, user = env
        instructions = ("# 何时启动\n\n分析完成后提交 tool_result.analyze；"
                        "用户回复 confirm 后进入完成态。")
        r = svc.create_user_skill(_payload(workflow=self._wf_with_guards(),
                                           instructions=instructions))
        assert r["ok"] is True, r
        assert (user / "my-skill" / "workflow.json").is_file()

    def test_playbook_without_workflow_unaffected(self, env):
        svc, _ = env
        r = svc.create_user_skill(_payload(workflow=None))
        assert r["ok"] is True and r["kind"] == "normal"


class TestToolLayer:
    def test_tool_execute_success(self, env):
        r = asyncio.run(SkillCreateTool().execute(**_payload()))
        assert r.success is True
        assert "my-skill" in r.message

    def test_tool_execute_failure_carries_errors(self, env):
        bad = _payload(workflow={"initial": "s0", "states": {"s0": {}}})
        r = asyncio.run(SkillCreateTool().execute(**bad))
        assert r.success is False
        assert r.data["errors"]

    def test_tool_registered_in_registry(self):
        from backend.tools import tool_registry
        assert tool_registry.get("skill_create") is not None


class TestRestEndpoint:
    def test_api_create_then_listed(self, env):
        from backend.main import api_skills_create, api_skills_list
        r = asyncio.run(api_skills_create(_payload()))
        assert r["ok"] is True, r
        listing = asyncio.run(api_skills_list())
        assert "my-skill" in [s["id"] for s in listing["skills"]]

    def test_api_create_conflict_returns_409(self, env):
        from backend.main import api_skills_create
        from fastapi.responses import JSONResponse
        assert asyncio.run(api_skills_create(_payload()))["ok"] is True
        r = asyncio.run(api_skills_create(_payload()))
        assert isinstance(r, JSONResponse) and r.status_code == 409
