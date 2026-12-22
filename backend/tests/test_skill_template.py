"""阶段 8：子 Skill 模板收窄校验测试（模板只能收窄，不能放宽安全门禁）。

模板 workflow.json 顶层声明 template_of 指向基 Skill，加载后对照基定义机械
校验收窄性：状态子集 / initial 一致 / final 子集 / 边必须存在于基定义 /
guard 只能更严 / 保留全部 slots / final 可达。任一违规 fail-closed
（拒绝注册模板并记录错误）。
"""

from __future__ import annotations

import json
import os

from backend.skill_engine import SkillRegistry, parse_definition
from backend.skill_engine.template import validate_template_narrowing


def _sm_pkg(root: str, skill_id: str, data: dict) -> str:
    """写标准包（SKILL.md + workflow.json），返回包目录。"""
    pkg = os.path.join(root, skill_id)
    os.makedirs(pkg, exist_ok=True)
    with open(os.path.join(pkg, "SKILL.md"), "w", encoding="utf-8") as fh:
        fh.write(f"# {skill_id}\n\nversion: 1.0\n\n> 测试包。\n")
    with open(os.path.join(pkg, "workflow.json"), "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return pkg


# 最小基定义：验收门禁边 REVIEWING→VERIFIED（slot_equals guard）
BASE_SKILL = {
    "id": "base-review",
    "name": "评审基技能",
    "version": "1.0",
    "description": "最小基定义：验收门禁边 REVIEWING→VERIFIED（slot_equals guard）。",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"slot_equals": ["target", "ok"]}},
        ]},
        "RUNNING": {"allowed_transitions": [
            {"to": "REVIEWING", "guard": {"tool_result_success": "run"}},
        ]},
        "VERIFIED": {"final": True},
        "REJECTED": {"final": True},
    },
}

# 合法收窄模板：状态子集（去掉 RUNNING/REJECTED）+ guard 加严（追加原子条件）
VALID_TEMPLATE = {
    "id": "tpl-valid",
    "name": "合法收窄模板",
    "version": "1.0",
    "description": "状态子集 + guard 加严。",
    "template_of": "base-review",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"all": [
                {"slot_equals": ["target", "ok"]},
                {"slot_equals": ["target", "exact"]},
            ]}},
        ]},
        "VERIFIED": {"final": True},
    },
}

# 违规变体 2：新增基定义不存在的边 REVIEWING→REJECTED
TPL_NEW_EDGE = {
    "id": "tpl-new-edge",
    "name": "新增边模板",
    "version": "1.0",
    "description": "新增基定义不存在的边（放宽，拒绝）。",
    "template_of": "base-review",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"slot_equals": ["target", "ok"]}},
            {"to": "REJECTED", "guard": {"slot_equals": ["target", "bad"]}},
        ]},
        "VERIFIED": {"final": True},
        "REJECTED": {"final": True},
    },
}

# 违规变体 3：删除验收门禁 guard 原子条件（slot_equals → slot_present）
TPL_WEAK_GUARD = {
    "id": "tpl-weak-guard",
    "name": "删 guard 模板",
    "version": "1.0",
    "description": "删除验收门禁 guard 原子条件（放宽，拒绝）。",
    "template_of": "base-review",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"slot_present": "target"}},
        ]},
        "VERIFIED": {"final": True},
    },
}

# 违规变体 4：引入绕过评审的直达 VERIFIED 边（RUNNING→VERIFIED）
TPL_BYPASS = {
    "id": "tpl-bypass",
    "name": "绕过评审模板",
    "version": "1.0",
    "description": "引入绕过评审的直达 VERIFIED 边（放宽，拒绝）。",
    "template_of": "base-review",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"slot_equals": ["target", "ok"]}},
        ]},
        "RUNNING": {"allowed_transitions": [
            {"to": "REVIEWING", "guard": {"tool_result_success": "run"}},
            {"to": "VERIFIED", "guard": {"slot_equals": ["target", "ok"]}},
        ]},
        "VERIFIED": {"final": True},
    },
}

# 违规变体 5：template_of 指向不存在的基 Skill
TPL_GHOST_BASE = {
    "id": "tpl-ghost",
    "name": "指向幽灵基模板",
    "version": "1.0",
    "description": "template_of 指向不存在的基 Skill（拒绝）。",
    "template_of": "ghost-base",
    "slots": [{"name": "target", "label": "目标", "type": "string", "required": True}],
    "initial": "REVIEWING",
    "states": {
        "REVIEWING": {"allowed_transitions": [
            {"to": "VERIFIED", "guard": {"slot_equals": ["target", "ok"]}},
        ]},
        "VERIFIED": {"final": True},
    },
}


def _base_def(reg: SkillRegistry):
    definition, errs = reg.register(BASE_SKILL)
    assert definition is not None, errs
    return definition


class TestTemplateNarrowing:
    """用例[1]：合法收窄模板通过校验并注册。"""

    def test_valid_narrowing_passes_validation(self):
        base_def = _base_def(SkillRegistry())
        tpl_def, errs = parse_definition(VALID_TEMPLATE)
        assert errs == [], errs
        assert validate_template_narrowing(tpl_def, base_def) == []

    def test_valid_narrowing_registers_via_load(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "base-review", BASE_SKILL)
        _sm_pkg(root, "tpl-valid", VALID_TEMPLATE)
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors
        assert reg.get("base-review") is not None
        assert reg.get("tpl-valid") is not None

    def _assert_rejected(self, root: str, template: dict, *substrings: str):
        """集成断言：违规模板 fail-closed，get 返回 None、errors 含记录。"""
        _sm_pkg(root, "base-review", BASE_SKILL)
        _sm_pkg(root, template["id"], template)
        reg = SkillRegistry(root)
        errors = reg.load()
        assert template["id"] in errors, errors
        for sub in substrings:
            assert any(sub in e for e in errors[template["id"]]), \
                f"{template['id']} 错误 {errors[template['id']]} 缺少 {sub!r}"
        assert reg.get(template["id"]) is None
        assert template["id"] in reg.errors()

    def test_new_edge_not_in_base_rejected(self, tmp_path):
        """用例[2]：新增基定义不存在的边被拒绝。"""
        base_def = _base_def(SkillRegistry())
        tpl_def, errs = parse_definition(TPL_NEW_EDGE)
        assert errs == [], errs
        verrs = validate_template_narrowing(tpl_def, base_def)
        assert verrs, "新增边必须被拒绝"
        assert any("REVIEWING→REJECTED" in e and "不在基定义中" in e for e in verrs)
        self._assert_rejected(str(tmp_path / "skills"), TPL_NEW_EDGE,
                              "REVIEWING→REJECTED", "不在基定义中")

    def test_guard_atom_removed_rejected(self, tmp_path):
        """用例[3]：删除验收门禁 guard 条件被拒绝。"""
        base_def = _base_def(SkillRegistry())
        tpl_def, errs = parse_definition(TPL_WEAK_GUARD)
        assert errs == [], errs
        verrs = validate_template_narrowing(tpl_def, base_def)
        assert verrs, "删除 guard 原子条件必须被拒绝"
        assert any("guard 弱于基定义" in e or "缺失原子条件" in e for e in verrs)
        self._assert_rejected(str(tmp_path / "skills"), TPL_WEAK_GUARD,
                              "guard 弱于基定义", "缺失原子条件")

    def test_direct_verified_bypass_rejected(self, tmp_path):
        """用例[4]：引入绕过评审的直达 VERIFIED 边被拒绝。"""
        base_def = _base_def(SkillRegistry())
        tpl_def, errs = parse_definition(TPL_BYPASS)
        assert errs == [], errs
        verrs = validate_template_narrowing(tpl_def, base_def)
        assert verrs, "直达 VERIFIED 边必须被拒绝"
        assert any("RUNNING→VERIFIED" in e and "不在基定义中" in e for e in verrs)
        self._assert_rejected(str(tmp_path / "skills"), TPL_BYPASS,
                              "RUNNING→VERIFIED", "不在基定义中")

    def test_template_of_missing_base_rejected(self, tmp_path):
        """用例[5]：template_of 指向不存在的基 Skill 被拒绝。"""
        root = str(tmp_path / "skills")
        _sm_pkg(root, "tpl-ghost", TPL_GHOST_BASE)  # 不写基包
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "tpl-ghost" in errors, errors
        assert any("ghost-base" in e and "未注册" in e and "fail-closed" in e
                   for e in errors["tpl-ghost"])
        assert reg.get("tpl-ghost") is None
        assert "tpl-ghost" in reg.errors()


# ---- 真实技能模板包自测（阶段 8 收窄校验：只能收窄，不能放宽安全门禁） ----
_SKILLS_ROOT = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "skills",
)
_COLLAB_SKILL_IDS = ("collaboration-workflow",)


class TestRealSkillTemplates:
    """用例[1]：技能包被 registry 加载且无错误。"""

    def test_templates_loaded_without_errors(self):
        reg = SkillRegistry(_SKILLS_ROOT)
        errors = reg.load()
        assert errors == {}, errors
        for skill_id in _COLLAB_SKILL_IDS:
            d = reg.get(skill_id)
            assert d is not None, skill_id
            assert d.turn_handler == "collaboration", skill_id
