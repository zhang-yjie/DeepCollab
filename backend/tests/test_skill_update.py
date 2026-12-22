"""skill_update 结构化修改用户技能包测试（PATCH 语义：省略=保留现值）。

覆盖：部分字段修改保留现值、version 沿用、workflow 替换/移除/补加、
triggers/roles 替换与清除、内置/未知/活跃实例拒绝、非法定义不写盘、
注册失败回滚、手工改坏包的 instructions 处理、工具层与 REST 端点。
"""

from __future__ import annotations

import asyncio
import json
import sqlite3

import pytest

from backend.skill_engine.service import init_skill_service, reset_skill_service
from backend.tools.skill_tools import SkillCreateTool, SkillUpdateTool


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
    conn = sqlite3.connect(str(tmp_path / "update.db"))
    svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                             state_file=str(tmp_path / "skills_state.json"))
    yield svc, user
    reset_skill_service()
    conn.close()


def _created(svc, **overrides) -> dict:
    r = svc.create_user_skill(_payload(**overrides))
    assert r["ok"] is True, r
    return r


class TestUpdatePatchSemantics:
    def test_partial_update_keeps_other_fields(self, env):
        svc, user = env
        _created(svc)
        r = svc.update_user_skill({"skill_id": "my-skill",
                                   "description": "新描述"})
        assert r["ok"] is True, r
        d = svc.registry.get("my-skill")
        assert d.description == "新描述"
        assert d.name == "我的技能"
        assert d.version == "1.0"
        assert d.triggers == ("开始我的技能",)
        assert d.kind == "state_machine"
        body = (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8")
        assert "按步骤执行" in body
        assert "新描述" in body

    def test_version_kept_when_omitted_replaced_when_given(self, env):
        svc, _ = env
        _created(svc)
        assert svc.update_user_skill({"skill_id": "my-skill",
                                      "description": "x"})["ok"] is True
        assert svc.registry.get("my-skill").version == "1.0"
        assert svc.update_user_skill({"skill_id": "my-skill",
                                      "version": "1.1"})["ok"] is True
        assert svc.registry.get("my-skill").version == "1.1"

    def test_workflow_null_removes_state_machine(self, env):
        svc, user = env
        _created(svc)
        r = svc.update_user_skill({"skill_id": "my-skill", "workflow": None})
        assert r["ok"] is True and r["kind"] == "normal"
        assert not (user / "my-skill" / "workflow.json").exists()
        assert svc.registry.get("my-skill").kind == "normal"

    def test_normal_skill_gains_workflow(self, env):
        svc, user = env
        _created(svc, workflow=None)
        r = svc.update_user_skill({"skill_id": "my-skill",
                                   "workflow": _workflow()})
        assert r["ok"] is True and r["kind"] == "state_machine"
        wf = json.loads((user / "my-skill" / "workflow.json")
                        .read_text(encoding="utf-8"))
        assert wf["id"] == "my-skill"

    def test_triggers_and_roles_replace_and_clear(self, env):
        svc, _ = env
        _created(svc, roles={"main": {"label": "主控"}}, default_role="main")
        r = svc.update_user_skill({"skill_id": "my-skill",
                                   "triggers": ["新触发词"],
                                   "roles": None})
        assert r["ok"] is True, r
        d = svc.registry.get("my-skill")
        assert d.triggers == ("新触发词",)
        assert dict(d.roles) == {}
        r2 = svc.update_user_skill({"skill_id": "my-skill", "triggers": []})
        assert r2["ok"] is True
        assert svc.registry.get("my-skill").triggers == ()

    def test_multiple_triggers_rejected_keeps_old_value(self, env):
        svc, _ = env
        _created(svc)
        r = svc.update_user_skill({"skill_id": "my-skill",
                                   "triggers": ["/a", "/b"]})
        assert r["ok"] is False and r["error"] == "invalid_triggers"
        assert svc.registry.get("my-skill").triggers == ("开始我的技能",)

    def test_update_then_reload_still_loaded(self, env):
        svc, _ = env
        _created(svc)
        assert svc.update_user_skill({"skill_id": "my-skill",
                                      "description": "更新后"})["ok"] is True
        reload_r = svc.reload()
        assert reload_r["errors"].get("my-skill") is None
        assert svc.registry.get("my-skill").description == "更新后"


class TestUpdateRejects:
    def test_reject_builtin_and_unknown(self, env):
        svc, _ = env
        r = svc.update_user_skill({"skill_id": "b-sm", "name": "改内置"})
        assert r["ok"] is False and r["error"] == "builtin_readonly"
        r2 = svc.update_user_skill({"skill_id": "nope", "name": "x"})
        assert r2["ok"] is False and r2["error"] == "not_found"

    def test_reject_active_instances_then_allowed_after_abort(self, env):
        svc, _ = env
        _created(svc)
        inst = svc.runtime.start("conv1", "my-skill", {})
        r = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        assert r["ok"] is False and r["error"] == "active_instances"
        assert r["active_instances"] == 1
        svc.runtime.abort(inst.instance_id, "evt-1", "测试中止")
        r2 = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        assert r2["ok"] is True, r2
        assert svc.registry.get("my-skill").name == "改名"

    def test_rejection_carries_cross_conversation_blockers(self, env):
        """本会话实例已中止后，其他会话的活跃实例仍阻塞；拒绝须携带明细供中止。"""
        svc, _ = env
        _created(svc)
        inst_a = svc.runtime.start("conv-A", "my-skill", {})
        inst_b = svc.runtime.start("conv-B", "my-skill", {})
        svc.runtime.abort(inst_a.instance_id, "evt-a", "本会话中止")
        r = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        assert r["ok"] is False and r["error"] == "active_instances"
        assert r["active_instances"] == 1
        blocker = r["blocking_instances"][0]
        assert blocker["instance_id"] == inst_b.instance_id
        assert blocker["conversation_id"] == "conv-B"
        assert "skill_abort" in r["message"]
        svc.runtime.abort(blocker["instance_id"], "evt-b", "跨会话中止阻塞实例")
        r2 = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        assert r2["ok"] is True, r2

    def test_invalid_definition_leaves_files_untouched(self, env):
        svc, user = env
        _created(svc)
        before = (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8")
        bad_wf = {"initial": "s0",
                  "states": {"s0": {"allowed_transitions": [
                      {"to": "done", "guard": {"tool_result_success": "analyze"}}]},
                      "done": {"final": True}}}
        r = svc.update_user_skill({"skill_id": "my-skill", "workflow": bad_wf})
        assert r["ok"] is False and r["error"] == "invalid_definition"
        assert any("tool_result.analyze" in e for e in r["errors"])
        assert (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8") == before
        assert svc.registry.get("my-skill").name == "我的技能"

    def test_register_failure_rolls_back(self, env, monkeypatch):
        svc, user = env
        _created(svc)
        before = (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8")
        monkeypatch.setattr(svc, "reload",
                            lambda: {"errors": {"my-skill": ["模拟注册失败"]},
                                     "loaded": 0})
        r = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        monkeypatch.undo()
        assert r["ok"] is False and r["error"] == "register_failed"
        assert (user / "my-skill" / "SKILL.md").read_text(encoding="utf-8") == before
        assert svc.registry.get("my-skill").name == "我的技能"

    def test_hand_edited_package_requires_explicit_instructions(self, env):
        svc, user = env
        _created(svc)
        pkg = user / "my-skill"
        (pkg / "SKILL.md").write_text(
            "# 我的技能\n\nversion: 1.0\n\n> 描述\n", encoding="utf-8")
        svc.reload()
        r = svc.update_user_skill({"skill_id": "my-skill", "name": "改名"})
        assert r["ok"] is False and r["error"] == "missing_field"
        r2 = svc.update_user_skill({"skill_id": "my-skill", "name": "改名",
                                    "instructions": "新正文"})
        assert r2["ok"] is True, r2
        body = (pkg / "SKILL.md").read_text(encoding="utf-8")
        assert "新正文" in body and "改名" in body


class TestToolLayer:
    def test_tool_execute_success(self, env):
        assert asyncio.run(SkillCreateTool().execute(**_payload())).success is True
        r = asyncio.run(SkillUpdateTool().execute(skill_id="my-skill",
                                                  description="工具改"))
        assert r.success is True
        assert "my-skill" in r.message

    def test_tool_execute_failure_carries_errors(self, env):
        assert asyncio.run(SkillCreateTool().execute(**_payload())).success is True
        r = asyncio.run(SkillUpdateTool().execute(
            skill_id="my-skill",
            workflow={"initial": "s0", "states": {"s0": {}}}))
        assert r.success is False
        assert r.data["errors"]

    def test_tool_registered_and_in_main_toolset(self):
        from backend.tools import MAIN_TOOLSET, tool_registry
        assert tool_registry.get("skill_update") is not None
        assert "skill_update" in MAIN_TOOLSET


class TestRestEndpoint:
    def test_api_update_then_listed(self, env):
        from backend.main import api_skills_create, api_skills_list, api_skills_update
        assert asyncio.run(api_skills_create(_payload()))["ok"] is True
        r = asyncio.run(api_skills_update("my-skill", {"description": "REST 改"}))
        assert r["ok"] is True, r
        listing = asyncio.run(api_skills_list())
        item = [s for s in listing["skills"] if s["id"] == "my-skill"][0]
        assert item["description"] == "REST 改"

    def test_api_update_error_codes(self, env):
        from backend.main import api_skills_create, api_skills_update
        from fastapi.responses import JSONResponse
        assert asyncio.run(api_skills_create(_payload()))["ok"] is True
        r404 = asyncio.run(api_skills_update("nope", {"name": "x"}))
        assert isinstance(r404, JSONResponse) and r404.status_code == 404
        r403 = asyncio.run(api_skills_update("b-sm", {"name": "x"}))
        assert isinstance(r403, JSONResponse) and r403.status_code == 403
        svc = env[0]
        inst = svc.runtime.start("conv9", "my-skill", {})
        r409 = asyncio.run(api_skills_update("my-skill", {"name": "x"}))
        assert isinstance(r409, JSONResponse) and r409.status_code == 409
        svc.runtime.abort(inst.instance_id, "evt-9", "清理")

    def test_api_update_rejection_carries_blockers(self, env):
        import json as _json
        from backend.main import api_skills_create, api_skills_update
        from fastapi.responses import JSONResponse
        assert asyncio.run(api_skills_create(_payload()))["ok"] is True
        svc = env[0]
        inst = svc.runtime.start("conv-rest", "my-skill", {})
        r409 = asyncio.run(api_skills_update("my-skill", {"name": "x"}))
        assert isinstance(r409, JSONResponse) and r409.status_code == 409
        body = _json.loads(r409.body)
        assert body["active_instances"] == 1
        assert body["blocking_instances"][0]["instance_id"] == inst.instance_id
