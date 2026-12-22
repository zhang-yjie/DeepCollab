"""协作流程型技能 front matter 解析与校验测试（规范第 8 节）。"""

from __future__ import annotations

import pytest

from backend.skill_engine.definition import (
    normalize_package_meta,
    parse_skill_front_matter,
    validate_flow_body,
)
from backend.skill_engine.registry import SkillRegistry


def _write_pkg(root, skill_id, md):
    import os
    pkg = os.path.join(root, skill_id)
    os.makedirs(pkg, exist_ok=True)
    with open(os.path.join(pkg, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write(md)
    return pkg


_VALID_FLOW_MD = """---
schema_version: skill-package.v1
name: 协作测试
triggers: ["协作测试"]
default_role: main
turn_handler: collaboration
roles:
  main: {label: 大哥}
  expert: {label: 专家}
  worker: {label: 临时工}
flow:
  - id: a
    title: A
    role: worker
    accept_role: expert
final_accept: {exit: done}
---
# 协作测试

> 测试

## 停靠与推进

继续

## 角色与验收规则

规则
"""


def _base_meta(flow=None, final_accept=None, roles=None, triggers=None,
               turn_handler="collaboration"):
    meta = {
        "schema_version": "skill-package.v1",
        "triggers": triggers if triggers is not None else ["协作分工"],
        "turn_handler": turn_handler,
        "roles": roles if roles is not None else {
            "main": {"label": "大哥"},
            "expert": {"label": "专家"},
            "worker": {"label": "临时工"},
        },
    }
    if flow is not None:
        meta["flow"] = flow
    if final_accept is not None:
        meta["final_accept"] = final_accept
    return meta


def _valid_flow():
    return [
        {"id": "requirement", "title": "需求分析", "type": "plan",
         "role": "expert", "accept_role": "expert",
         "content": "澄清需求", "exit": "输出规格"},
        {"id": "implement", "title": "实施", "type": "task",
         "role": "worker", "accept_role": "expert",
         "content": "按规格实施", "exit": "输出结果"},
    ]


def test_flow_parsed_with_accept_role():
    errors: list[str] = []
    fields = normalize_package_meta(
        _base_meta(flow=_valid_flow(),
                   final_accept={"role": "expert", "exit": "全部完成"}), errors)
    assert errors == [], errors
    assert len(fields["flow"]) == 2
    assert fields["flow"][0].accept_role == "expert"
    assert fields["flow"][1].stage_type == "task"
    assert fields["final_accept"].exit == "全部完成"
    assert fields["final_accept"].role == "expert"


def test_flow_without_accept_role_uses_expert_default():
    flow = _valid_flow()
    del flow[0]["accept_role"]
    del flow[1]["accept_role"]
    errors: list[str] = []
    fields = normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "全部完成"}), errors)
    assert errors == [], errors
    assert fields["flow"][0].accept_role == "expert"


def test_flow_missing_expert_role_with_default_accept_rejected():
    flow = [
        {"id": "a", "title": "A", "role": "worker"},
    ]
    roles = {"main": {"label": "大哥"}, "worker": {"label": "临时工"}}
    errors: list[str] = []
    fields = normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "x"}, roles=roles), errors)
    assert any("expert" in e for e in errors), errors
    assert fields["flow"][0].accept_role == "expert"


def test_flow_missing_id_rejected():
    flow = [{"title": "无 id", "role": "worker"}]
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "x"}), errors)
    assert any("id" in e for e in errors)


def test_flow_duplicate_id_rejected():
    flow = _valid_flow() + [{"id": "requirement", "title": "重复",
                             "role": "worker"}]
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "x"}), errors)
    assert any("重复" in e for e in errors)


def test_flow_bad_type_rejected():
    flow = [{"id": "a", "title": "A", "role": "worker", "type": "hack"}]
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "x"}), errors)
    assert any("type" in e for e in errors)


def test_flow_role_not_in_roles_rejected():
    flow = [{"id": "a", "title": "A", "role": "ghost"}]
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=flow, final_accept={"exit": "x"}), errors)
    assert any("ghost" in e for e in errors)


def test_flow_missing_final_accept_rejected():
    errors: list[str] = []
    normalize_package_meta(_base_meta(flow=_valid_flow()), errors)
    assert any("final_accept" in e for e in errors)


def test_flow_empty_triggers_rejected():
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=_valid_flow(), final_accept={"exit": "x"},
                   triggers=[]), errors)
    assert any("triggers" in e for e in errors)


def test_flow_multiple_triggers_rejected():
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=_valid_flow(), final_accept={"exit": "x"},
                   triggers=["/a", "/b"]), errors)
    assert any("一个触发词" in e for e in errors)


def test_flow_wrong_turn_handler_rejected():
    errors: list[str] = []
    normalize_package_meta(
        _base_meta(flow=_valid_flow(), final_accept={"exit": "x"},
                   turn_handler=""), errors)
    assert any("turn_handler" in e for e in errors)


def test_normal_skill_without_flow_unaffected():
    errors: list[str] = []
    fields = normalize_package_meta(
        {"schema_version": "skill-package.v1", "triggers": ["x"]}, errors)
    assert errors == []
    assert fields["flow"] == () and fields["final_accept"] is None


def test_validate_flow_body_checks_sections():
    assert validate_flow_body("## 停靠与推进\nx\n## 角色与验收规则\ny") == []
    errs = validate_flow_body("## 目标\nxx")
    assert len(errs) == 2 and any("停靠" in e for e in errs)


def test_flow_front_matter_end_to_end_parse():
    md = (
        "---\nschema_version: skill-package.v1\n"
        "triggers: [\"协作分工\"]\nturn_handler: collaboration\n"
        "roles: {main: {label: 大哥}, expert: {label: 专家}, worker: {label: 临时工}}\n"
        "flow:\n"
        "  - id: a\n    title: A\n    role: worker\n"
        "final_accept: {exit: done}\n"
        "---\n# 技能\n\n## 停靠与推进\n继续\n## 角色与验收规则\n规则\n"
    )
    meta, body, errors = parse_skill_front_matter(md)
    assert errors == []
    errs: list[str] = []
    fields = normalize_package_meta(meta, errs)
    assert errs == [], errs
    assert fields["flow"][0].accept_role == "expert"
    assert validate_flow_body(body) == []


def _flow_payload(skill_id="collab-svc", **overrides):
    import json
    payload = {
        "skill_id": skill_id,
        "name": "协作技能",
        "description": "协作流程测试",
        "instructions": (
            "# 何时启动\n\n按阶段执行。\n\n## 停靠与推进\n\n继续\n\n"
            "## 角色与验收规则\n\n规则\n"),
        "workflow": None,
        "triggers": ["协作服务"],
        "turn_handler": "collaboration",
        "roles": {
            "main": {"label": "大哥"},
            "expert": {"label": "专家"},
            "worker": {"label": "临时工"},
        },
        "flow": [
            {"id": "a", "title": "A", "role": "worker", "accept_role": "expert",
             "content": "做A", "exit": "A完成"},
        ],
        "final_accept": {"exit": "全部完成"},
    }
    payload.update(overrides)
    return json.loads(json.dumps(payload))


class TestRegistryFlowMeta:
    def test_valid_flow_pkg_registers_with_flow_and_final_accept(self, tmp_path):
        root = str(tmp_path / "skills")
        _write_pkg(root, "collab-ok", _VALID_FLOW_MD)
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("collab-ok")
        assert d is not None
        assert d.turn_handler == "collaboration"
        assert d.flow[0].accept_role == "expert"
        assert d.flow[0].role == "worker"
        assert d.final_accept.exit == "done"
        assert d.final_accept.role == "expert"

    def test_missing_final_accept_pkg_rejected(self, tmp_path):
        root = str(tmp_path / "skills")
        _write_pkg(root, "collab-bad", _VALID_FLOW_MD.replace(
            "final_accept: {exit: done}\n", ""))
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "collab-bad" in errors
        assert any("final_accept" in e for e in errors["collab-bad"])
        assert reg.get("collab-bad") is None

    def test_missing_body_sections_pkg_rejected(self, tmp_path):
        root = str(tmp_path / "skills")
        md = _VALID_FLOW_MD.replace("## 停靠与推进\n\n继续\n\n", "")
        _write_pkg(root, "collab-nobody", md)
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "collab-nobody" in errors
        assert any("停靠与推进" in e for e in errors["collab-nobody"])
        assert reg.get("collab-nobody") is None

    def test_definition_to_dict_outputs_flow_and_final_accept(self, tmp_path):
        root = str(tmp_path / "skills")
        _write_pkg(root, "collab-ok", _VALID_FLOW_MD)
        reg = SkillRegistry(root)
        reg.load()
        d = reg.get("collab-ok").to_dict()
        assert d["flow"][0]["accept_role"] == "expert"
        assert d["final_accept"]["exit"] == "done"


class TestServiceFlowMeta:
    @pytest.fixture
    def svc(self, tmp_path):
        import sqlite3
        from backend.skill_engine.service import (
            get_skill_service,
            init_skill_service,
            reset_skill_service,
        )
        builtin = tmp_path / "builtin_skills"
        user = tmp_path / "user_skills"
        builtin.mkdir()
        user.mkdir()
        conn = sqlite3.connect(str(tmp_path / "flow.db"))
        init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                           state_file=str(tmp_path / "skills_state.json"))
        yield get_skill_service(), user
        reset_skill_service()
        conn.close()

    def test_create_with_flow_and_final_accept(self, svc):
        s, user = svc
        r = s.create_user_skill(_flow_payload())
        assert r["ok"] is True, r
        md = (user / "collab-svc" / "SKILL.md").read_text(encoding="utf-8")
        assert "flow:" in md and "accept_role: expert" in md
        assert "final_accept:" in md
        d = s.registry.get("collab-svc")
        assert d is not None
        assert d.flow[0].accept_role == "expert"
        assert d.final_accept.exit == "全部完成"

    def test_update_with_flow_and_final_accept(self, svc):
        s, user = svc
        assert s.create_user_skill(_flow_payload())["ok"] is True
        r = s.update_user_skill(_flow_payload(
            skill_id="collab-svc",
            flow=[{"id": "b", "title": "B", "role": "worker",
                   "accept_role": "expert", "content": "做B", "exit": "B完成"}],
            final_accept={"role": "expert", "exit": "B全部通过"},
        ))
        assert r["ok"] is True, r
        d = s.registry.get("collab-svc")
        assert d.flow[0].id == "b"
        assert d.final_accept.exit == "B全部通过"

    def test_update_flow_null_clears_flow(self, svc):
        s, _ = svc
        assert s.create_user_skill(_flow_payload())["ok"] is True
        r = s.update_user_skill(_flow_payload(
            skill_id="collab-svc",
            turn_handler="",
            flow=None,
            final_accept=None,
        ))
        assert r["ok"] is True, r
        d = s.registry.get("collab-svc")
        assert d.flow == () and d.final_accept is None

    def test_create_invalid_flow_rejected(self, svc):
        s, _ = svc
        r = s.create_user_skill(_flow_payload(
            flow=[{"id": "x", "title": "X", "role": "ghost"}]))
        assert r["ok"] is False
        assert r["error"] == "invalid_definition"
        assert any("ghost" in e for e in r["errors"])

    def test_create_invalid_flow_type_rejected(self, svc):
        s, _ = svc
        r = s.create_user_skill(_flow_payload(flow={"id": "x"}))
        assert r["ok"] is False and r["error"] == "invalid_flow"

    def test_create_invalid_final_accept_type_rejected(self, svc):
        s, _ = svc
        r = s.create_user_skill(_flow_payload(final_accept=["x"]))
        assert r["ok"] is False and r["error"] == "invalid_final_accept"


class TestToolFlowSchema:
    def test_skill_create_tool_parameters_include_flow(self):
        from backend.tools.skill_tools import SkillCreateTool
        t = SkillCreateTool()
        props = t.parameters["properties"]
        assert "flow" in props and props["flow"]["type"] == "array"
        assert "final_accept" in props and props["final_accept"]["type"] == "object"

    def test_skill_update_tool_parameters_include_flow(self):
        from backend.tools.skill_tools import SkillUpdateTool
        t = SkillUpdateTool()
        props = t.parameters["properties"]
        assert "flow" in props and "final_accept" in props

    def test_skill_create_tool_description_mentions_flow_requirements(self):
        from backend.tools.skill_tools import SkillCreateTool
        desc = SkillCreateTool().description
        assert "turn_handler: collaboration" in desc
        assert "final_accept" in desc
        assert "accept_role" in desc

    def test_skill_update_tool_description_mentions_engine_linkage(self):
        from backend.tools.skill_tools import SkillUpdateTool
        desc = SkillUpdateTool().description
        assert "flow" in desc and "turn_handler" in desc


class TestBuiltinFlowPackages:
    """仓库 skills/ 下协作流程型内置包按新模板格式可加载。"""

    def test_all_flow_pkgs_register_clean(self):
        import os
        repo = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "skills")
        reg = SkillRegistry(repo)
        errors = reg.load()
        assert errors == {}, errors
        for sid in ("collaboration-workflow",):
            d = reg.get(sid)
            assert d is not None, f"{sid} 未注册"
            assert d.turn_handler == "collaboration"
            assert d.flow and all(s.accept_role for s in d.flow)
            assert d.final_accept is not None

    def test_flow_pkgs_contain_required_body_sections(self):
        import os
        repo = os.path.join(os.path.dirname(os.path.dirname(
            os.path.dirname(os.path.abspath(__file__)))), "skills")
        for sid in ("collaboration-workflow",):
            path = os.path.join(repo, sid, "SKILL.md")
            text = open(path, encoding="utf-8").read()
            assert "停靠与推进" in text and "角色与验收规则" in text
            assert "pause" not in text
