"""技能包自动修复测试：可修复项写回、备份、不可修复项保留、来源限定。"""

from __future__ import annotations

import json

from backend.skill_engine.autorepair import (
    repair_package,
    repair_user_packages,
)
from backend.skill_engine.definition import (
    normalize_package_meta,
    parse_skill_front_matter,
    validate_flow_body,
)
from backend.skill_engine.registry import SkillRegistry


_BROKEN_MD = """---
schema_version: skill-package.v1
triggers: ["/broken", "extra"]
default_role: main
turn_handler: collab
roles:
  main: {label: 大哥}
flow:
  - id: a
    title: 阶段A
    role: expert
    type: plan
    content: 做事
    exit: 完成
final_accept:
  role: expert
  exit: 全部通过
---

# 修复测试

> 自动修复测试技能

正文内容保留验证
"""

_HEALTHY_MD = """---
schema_version: skill-package.v1
triggers: ["/ok"]
default_role: main
turn_handler: collaboration
roles:
  main: {label: 大哥}
  expert: {label: 专家}
flow:
  - id: a
    title: 阶段A
    role: expert
    content: 做事
    exit: 完成
final_accept:
  role: expert
  exit: 全部通过
---

# OK

> ok

## 停靠与推进

规则

## 角色与验收规则

规则
"""


def _write_pkg(tmp_path, name, text, workflow=None):
    pkg = tmp_path / name
    pkg.mkdir()
    (pkg / "SKILL.md").write_text(text, encoding="utf-8")
    if workflow is not None:
        (pkg / "workflow.json").write_text(
            json.dumps(workflow, ensure_ascii=False), encoding="utf-8")
    return pkg


def test_repair_fixes_front_matter_and_registers(tmp_path):
    pkg = _write_pkg(tmp_path, "broken-skill", _BROKEN_MD)
    actions = repair_package(str(pkg), "broken-skill")
    assert any("roles" in a for a in actions)
    assert any("turn_handler" in a for a in actions)
    assert any("触发词" in a for a in actions)
    text = (pkg / "SKILL.md").read_text(encoding="utf-8")
    meta, body, fm_errors = parse_skill_front_matter(text)
    assert fm_errors == []
    errors: list[str] = []
    normalize_package_meta(meta, errors)
    assert errors == []
    assert validate_flow_body(body) == []
    assert meta["turn_handler"] == "collaboration"
    assert len(meta["triggers"]) == 1
    assert "expert" in meta["roles"]


def test_repair_registers_via_registry(tmp_path):
    _write_pkg(tmp_path, "broken-skill", _BROKEN_MD)
    registry = SkillRegistry(root_dir=str(tmp_path))
    errors = registry.load(str(tmp_path), origin="user")
    assert "broken-skill" not in errors
    definition = registry.get("broken-skill")
    assert definition is not None
    assert definition.triggers == ("/broken",)


def test_repair_keeps_body_and_writes_backup(tmp_path):
    pkg = _write_pkg(tmp_path, "broken-skill", _BROKEN_MD)
    original = (pkg / "SKILL.md").read_text(encoding="utf-8")
    repair_package(str(pkg), "broken-skill")
    text = (pkg / "SKILL.md").read_text(encoding="utf-8")
    assert "正文内容保留验证" in text
    assert "## 停靠与推进" in text and "## 角色与验收规则" in text
    backup = pkg / "SKILL.md.repair-bak"
    assert backup.is_file()
    assert backup.read_text(encoding="utf-8") == original


def test_unrepairable_errors_left_untouched(tmp_path):
    no_fa = _HEALTHY_MD.replace("final_accept:\n  role: expert\n  exit: 全部通过\n", "")
    pkg = _write_pkg(tmp_path, "no-fa", no_fa)
    before = (pkg / "SKILL.md").read_text(encoding="utf-8")
    assert repair_package(str(pkg), "no-fa") == []
    assert (pkg / "SKILL.md").read_text(encoding="utf-8") == before
    assert not (pkg / "SKILL.md.repair-bak").exists()


def test_builtin_origin_not_repaired(tmp_path):
    _write_pkg(tmp_path, "broken-skill", _BROKEN_MD)
    before = (tmp_path / "broken-skill" / "SKILL.md").read_text(encoding="utf-8")
    registry = SkillRegistry(root_dir=str(tmp_path))
    errors = registry.load(str(tmp_path), origin="builtin")
    assert "broken-skill" in errors
    after = (tmp_path / "broken-skill" / "SKILL.md").read_text(encoding="utf-8")
    assert after == before
    assert not (tmp_path / "broken-skill" / "SKILL.md.repair-bak").exists()


def test_workflow_json_id_aligned(tmp_path):
    pkg = _write_pkg(tmp_path, "wf-skill", _BROKEN_MD,
                     workflow={"id": "wrong-id", "name": "x", "version": "1",
                               "initial": "s1",
                               "states": {"s1": {"transitions": []}}})
    actions = repair_package(str(pkg), "wf-skill")
    assert any("workflow.json" in a for a in actions)
    data = json.loads((pkg / "workflow.json").read_text(encoding="utf-8"))
    assert data["id"] == "wf-skill"


def test_repair_user_packages_scans_directory(tmp_path):
    _write_pkg(tmp_path, "broken-skill", _BROKEN_MD)
    _write_pkg(tmp_path, "healthy-skill", _HEALTHY_MD)
    report = repair_user_packages(str(tmp_path))
    assert set(report) == {"broken-skill"}
