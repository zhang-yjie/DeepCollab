"""Skill Package Runtime v1 P0：front matter 契约、触发词索引与激活（§3/§4/§5）。"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from backend.skill_engine.definition import (
    DEFAULT_CONTEXT,
    DEFAULT_ROLE,
    normalize_package_meta,
    parse_skill_front_matter,
)
from backend.skill_engine.errors import NotStateMachineError
from backend.skill_engine.registry import SkillRegistry
from backend.skill_engine.routing import resolve_chat_turn
from backend.skill_engine.service import (
    get_skill_service,
    init_skill_service,
    reset_skill_service,
)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _sm_pkg(root: str, skill_id: str, triggers=None, roles=None, stages=None) -> str:
    """创建测试状态机包；roles: {name: label}；stages: {name: {role, context}}。"""
    pkg = os.path.join(root, skill_id)
    lines: list[str] = []
    if triggers is not None or roles is not None or stages is not None:
        lines = ["---", "schema_version: skill-package.v1"]
        if triggers:
            lines.append("triggers: [" + ", ".join(f'"{t}"' for t in triggers) + "]")
        if roles:
            lines.append("roles:")
            for name, label in roles.items():
                lines.append(f"  {name}:")
                lines.append(f"    label: {label}")
        if stages:
            lines.append("stages:")
            for sname, sd in stages.items():
                lines.append(f"  {sname}:")
                lines.append(f"    role: {sd.get('role', 'main')}")
                lines.append(f"    context: {sd.get('context', 'shared_main')}")
        lines.append("---")
        lines.append("")
    fm = "\n".join(lines)
    _write(os.path.join(pkg, "SKILL.md"),
           f"{fm}# {skill_id}\n\nversion: 1.0\n\n> 测试包\n")
    _write(os.path.join(pkg, "workflow.json"), json.dumps({
        "id": skill_id, "name": skill_id, "version": "1.0", "description": "sm",
        "initial": "s1",
        "states": {"s1": {"allowed_transitions": [{"to": "done"}]},
                   "done": {"final": True}},
    }, ensure_ascii=False))
    return pkg


def _flow_pkg(root: str, skill_id: str, triggers=None) -> str:
    """创建测试普通方法型包（仅 SKILL.md，声明 turn_handler + flow 阶段表）。"""
    pkg = os.path.join(root, skill_id)
    fm = "---\nschema_version: skill-package.v1\ndefault_role: main\n"
    fm += "turn_handler: collaboration\n"
    if triggers:
        fm += "triggers: [" + ", ".join(f'"{t}"' for t in triggers) + "]\n"
    fm += (
        "roles:\n  main: {label: 大哥}\n  expert: {label: 专家}\n"
        "flow:\n  - id: s1\n    title: 阶段一\n    role: expert\n    type: plan\n"
        "    content: 做阶段一\n    exit: 输出结果\n"
        "final_accept: {exit: 全部完成}\n---\n\n"
    )
    _write(os.path.join(pkg, "SKILL.md"),
           f"{fm}# {skill_id}\n\nversion: 1.0\n\n> 测试流程包\n\n"
           "## 停靠与推进\n\n继续\n\n## 角色与验收规则\n\n规则\n")
    return pkg


class TestFrontMatter:
    def test_no_front_matter_returns_body(self):
        meta, body, errors = parse_skill_front_matter("# t\n\nbody\n")
        assert meta == {} and errors == [] and body.startswith("# t")

    def test_parse_yaml_front_matter(self):
        text = '---\ntriggers: ["/协作分工"]\ndefault_role: main\n---\n\n# t\n'
        meta, body, errors = parse_skill_front_matter(text)
        assert errors == []
        assert meta["triggers"] == ["/协作分工"]
        assert "# t" in body

    def test_unclosed_front_matter_fails_closed(self):
        meta, body, errors = parse_skill_front_matter("---\ntriggers: []\n# no close\n")
        assert errors and meta == {}

    def test_bad_yaml_fails_closed(self):
        meta, body, errors = parse_skill_front_matter("---\n: : :\n---\nbody\n")
        assert errors

    def test_unknown_schema_version_rejected(self):
        errors: list[str] = []
        normalize_package_meta({"schema_version": "skill-package.v9"}, errors)
        assert any("schema_version" in e for e in errors)

    def test_defaults_without_roles(self):
        errors: list[str] = []
        fields = normalize_package_meta({"schema_version": "skill-package.v1"}, errors)
        assert errors == []
        assert fields["default_role"] == DEFAULT_ROLE == "main"
        assert fields["default_context"] == DEFAULT_CONTEXT == "shared_main"
        assert fields["roles"] == {} and fields["stages"] == {}

    def test_invalid_context_rejected(self):
        errors: list[str] = []
        normalize_package_meta({"default_context": "isolated_now"}, errors)
        assert any("default_context" in e for e in errors)

    def test_stage_role_must_be_declared(self):
        errors: list[str] = []
        normalize_package_meta({
            "roles": {"main": {"label": "大哥"}},
            "stages": {"s1": {"role": "ghost"}},
        }, errors)
        assert any("ghost" in e for e in errors)

    def test_multiple_triggers_rejected(self):
        errors: list[str] = []
        normalize_package_meta(
            {"schema_version": "skill-package.v1", "triggers": ["/a", "/b"]},
            errors)
        assert any("一个触发词" in e for e in errors)


class TestRegistryMeta:
    def test_package_with_roles_and_triggers(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "meta-sm", triggers=["/协作分工"],
                roles={"main": "大哥", "worker": "临时工"},
                stages={"impl": {"role": "worker", "context": "isolated"}})
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("meta-sm")
        assert d is not None
        assert d.triggers == ("/协作分工",)
        assert set(d.roles) == {"main", "worker"}
        assert d.stages["impl"].role == "worker"
        assert d.stages["impl"].context == "isolated"
        assert d.default_role == "main" and d.default_context == "shared_main"

    def test_package_with_multiple_triggers_fails_closed(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "multi-trig", triggers=["/a", "/b"])
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "multi-trig" in errors
        assert any("一个触发词" in e for e in errors["multi-trig"])
        assert reg.get("multi-trig") is None

    def test_old_package_defaults(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "plain-sm")
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("plain-sm")
        assert d.triggers == () and d.roles == {}
        assert d.default_role == "main" and d.default_context == "shared_main"

    def test_handoff_unknown_role_fails_closed(self, tmp_path):
        root = str(tmp_path / "skills")
        pkg = _sm_pkg(root, "ho-sm", roles={"main": "大哥"})
        wf = json.loads(open(os.path.join(pkg, "workflow.json"), encoding="utf-8").read())
        wf["handoffs"] = [{"from": "ghost", "to": "main", "stage": "s1",
                           "type": "t1", "required": ["a"]}]
        _write(os.path.join(pkg, "workflow.json"), json.dumps(wf, ensure_ascii=False))
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "ho-sm" in errors and reg.get("ho-sm") is None

    def test_handoff_unknown_stage_fails_closed(self, tmp_path):
        root = str(tmp_path / "skills")
        pkg = _sm_pkg(root, "hs-sm", roles={"main": "大哥"})
        wf = json.loads(open(os.path.join(pkg, "workflow.json"), encoding="utf-8").read())
        wf["handoffs"] = [{"from": "main", "to": "main", "stage": "nope",
                           "type": "t1", "required": ["a"]}]
        _write(os.path.join(pkg, "workflow.json"), json.dumps(wf, ensure_ascii=False))
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "hs-sm" in errors

    def test_trigger_conflict_detected(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "conf-a", triggers=["/协作分工"])
        _sm_pkg(root, "conf-b", triggers=["/协作分工"])
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors  # 两包各自合法，仍注册
        conflicts = reg.trigger_conflicts()
        assert conflicts.get("/协作分工") == ["conf-a", "conf-b"]


class TestTriggerIndexAndActivation:
    @pytest.fixture
    def svc(self, tmp_path):
        conn = sqlite3.connect(str(tmp_path / "t.db"))
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        user_dir = tmp_path / "user_skills"
        user_dir.mkdir()
        _sm_pkg(str(user_dir), "trig-sm", triggers=["/协作分工"])
        _sm_pkg(str(skills_dir), "plain-sm")
        init_skill_service(conn=conn, root_dir=str(skills_dir),
                           user_dir=str(user_dir),
                           state_file=str(tmp_path / "skills_state.json"))
        yield get_skill_service()
        reset_skill_service()
        conn.close()

    def test_unique_hit_activates(self, svc):
        r = svc.activate_by_trigger("C1", "/协作分工")
        assert r["activated"] is True and r["skill_id"] == "trig-sm"
        assert svc.runtime.arbiter.route("C1") == "skill"

    def test_no_match_stays_solo(self, svc):
        r = svc.activate_by_trigger("C2", "随便聊聊天气")
        assert r["activated"] is False and r["reason"] == "no_match"
        assert svc.runtime.arbiter.route("C2") == "solo"

    def test_trigger_match_semantics(self, svc):
        assert svc.activate_by_trigger("C8", "我们来协作分工吧")["reason"] == "no_match"
        assert svc.activate_by_trigger("C8", "/协作分工 优化前端分页")["activated"] is True
        assert svc.activate_by_trigger("C8b", "/协作分工abc")["reason"] == "no_match"
        assert svc.activate_by_trigger("C8c", "/协作分工")["activated"] is True
        assert svc.activate_by_trigger("C9", "  /协作分工  ")["activated"] is True
        assert svc.activate_by_trigger("C10", "／协作分工")["activated"] is True
        assert svc.activate_by_trigger("C11", "/协作分工 吧")["activated"] is True

    def test_conflict_not_activating(self, svc, tmp_path):
        user_dir = tmp_path / "user_skills"
        _sm_pkg(str(user_dir), "trig-user", triggers=["/协作分工"])
        svc.reload()
        r = svc.activate_by_trigger("C3", "/协作分工")
        assert r["activated"] is False and r["reason"] == "trigger_conflict"
        assert svc.runtime.arbiter.route("C3") == "solo"

    def test_disabled_not_matched(self, svc):
        svc.set_enabled("trig-sm", False)
        r = svc.activate_by_trigger("C4", "/协作分工")
        assert r["activated"] is False
        svc.set_enabled("trig-sm", True)
        assert svc.activate_by_trigger("C4", "/协作分工")["activated"] is True

    def test_already_active_no_reactivate(self, svc):
        assert svc.activate_by_trigger("C5", "/协作分工")["activated"] is True
        r = svc.activate_by_trigger("C5", "/协作分工")
        assert r["activated"] is False and r["reason"] == "already_active"

    def test_resolve_chat_turn_activates(self, svc):
        r = resolve_chat_turn("C6", "/协作分工")
        assert r["mode"] == "skill" and r["skill_id"] == "trig-sm"
        assert r["activated_by_trigger"] is True
        assert r["trigger"] == "/协作分工"
        r2 = resolve_chat_turn("C6", "后续普通消息")
        assert r2["mode"] == "skill" and r2["activated_by_trigger"] is False

    def test_resolve_chat_turn_solo_on_no_match(self, svc):
        assert resolve_chat_turn("C7", "普通消息")["mode"] == "solo"

    def test_list_skills_exposes_triggers(self, svc):
        data = svc.list_skills()
        by_id = {s["id"]: s for s in data["skills"]}
        assert by_id["trig-sm"]["triggers"] == ["/协作分工"]
        assert by_id["plain-sm"]["triggers"] == []


class TestTurnHandlerNormalSkillActivation:
    @pytest.fixture
    def svc(self, tmp_path):
        conn = sqlite3.connect(str(tmp_path / "t.db"))
        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        user_dir = tmp_path / "user_skills"
        user_dir.mkdir()
        _flow_pkg(str(user_dir), "flow-th", triggers=["/协作分工"])
        _write(os.path.join(str(skills_dir), "plain-normal", "SKILL.md"),
               "---\nschema_version: skill-package.v1\n---\n\n# plain\n\n> 纯普通包\n")
        init_skill_service(conn=conn, root_dir=str(skills_dir),
                           user_dir=str(user_dir),
                           state_file=str(tmp_path / "skills_state.json"))
        yield get_skill_service()
        reset_skill_service()
        conn.close()

    def test_turn_handler_normal_skill_activates(self, svc):
        r = svc.activate_by_trigger("C1", "/协作分工")
        assert r["activated"] is True and r["skill_id"] == "flow-th"
        assert svc.runtime.arbiter.route("C1") == "skill"
        inst = svc.runtime.arbiter.active_instance("C1")
        assert inst is not None and inst.skill_id == "flow-th"

    def test_turn_handler_routed_in_chat_turn(self, svc):
        r = resolve_chat_turn("C2", "/协作分工")
        assert r["mode"] == "skill" and r["skill_id"] == "flow-th"
        assert r["turn_handler"] == "collaboration"

    def test_plain_normal_skill_still_rejected(self, svc):
        assert svc.registry.get("plain-normal").turn_handler == ""
        with pytest.raises(NotStateMachineError):
            svc.runtime.start("C3", "plain-normal")
