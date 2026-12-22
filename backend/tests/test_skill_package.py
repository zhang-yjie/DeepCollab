"""阶段 6：标准 Skill Package 发现/校验/迁移兼容（§13.1-13.2）。"""

from __future__ import annotations

import json
import os
import sqlite3
import sys

import pytest

from backend.skill_engine import (
    NotStateMachineError,
    SkillArbiter,
    SkillRegistry,
    SkillRepository,
    SkillRuntime,
)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _sm_pkg(root: str, skill_id: str = "demo-sm") -> str:
    pkg = os.path.join(root, skill_id)
    _write(os.path.join(pkg, "SKILL.md"),
           f"# {skill_id}\n\nversion: 2.0\n\n> 演示状态机包。\n")
    _write(os.path.join(pkg, "workflow.json"), json.dumps({
        "id": skill_id, "name": skill_id, "version": "2.0",
        "description": "sm",
        "initial": "s1",
        "states": {"s1": {"allowed_transitions": [{"to": "done"}]},
                   "done": {"final": True}},
    }, ensure_ascii=False))
    return pkg


def _normal_pkg(root: str, skill_id: str = "demo-normal") -> str:
    pkg = os.path.join(root, skill_id)
    _write(os.path.join(pkg, "SKILL.md"),
           f"# {skill_id}\n\nversion: 1.1\n\n> 普通方法型包，无状态机。\n")
    return pkg


class TestPackageDiscovery:
    def test_state_machine_package_registered(self, tmp_path):
        pkg = _sm_pkg(str(tmp_path / "skills"), "demo-sm")
        _write(os.path.join(pkg, "references", "method.md"), "# 方法\n")
        _write(os.path.join(pkg, "scripts", "check.py"), "print(1)\n")
        reg = SkillRegistry(str(tmp_path / "skills"))
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("demo-sm")
        assert d is not None and d.kind == "state_machine"
        assert d.definition_version == "v2.0"
        assert {"references/method.md", "scripts/check.py"} <= set(d.resources)
        assert d.package_dir == pkg or d.package_dir.endswith("demo-sm")

    def test_normal_package_no_state_machine(self, tmp_path):
        _normal_pkg(str(tmp_path / "skills"), "demo-normal")
        reg = SkillRegistry(str(tmp_path / "skills"))
        errors = reg.load()
        assert errors == {}, errors
        d = reg.get("demo-normal")
        assert d is not None and d.kind == "normal"
        assert d.initial == "" and d.states == {}

    def test_runtime_start_rejects_normal(self, tmp_path):
        _normal_pkg(str(tmp_path / "skills"), "demo-normal")
        reg = SkillRegistry(str(tmp_path / "skills"))
        reg.load()
        repo = SkillRepository(sqlite3.connect(str(tmp_path / "t.db")))
        repo.ensure_schema()
        rt = SkillRuntime(reg, repo, SkillArbiter(repo))
        with pytest.raises(NotStateMachineError):
            rt.start("C1", "demo-normal")
        assert rt.arbiter.route("C1") == "solo"

    def test_legacy_json_and_package_coexist(self, tmp_path):
        _sm_pkg(str(tmp_path / "skills"), "demo-sm")
        _write(os.path.join(str(tmp_path / "skills"), "legacy-a.json"), json.dumps({
            "id": "legacy-a", "name": "legacy", "version": "1.0",
            "initial": "x", "states": {"x": {"final": True}},
        }))
        reg = SkillRegistry(str(tmp_path / "skills"))
        errors = reg.load()
        assert errors == {}, errors
        assert reg.get("demo-sm") is not None
        assert reg.get("legacy-a") is not None

    def test_duplicate_id_fail_closed(self, tmp_path):
        root = str(tmp_path / "skills")
        _sm_pkg(root, "dup-id")
        _write(os.path.join(root, "dup-id.json"), json.dumps({
            "id": "dup-id", "name": "legacy dup", "version": "9.9",
            "initial": "z", "states": {"z": {"final": True}},
        }))
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "dup-id" in errors
        assert "冲突" in errors["dup-id"][0] or "fail-closed" in errors["dup-id"][0]
        assert reg.get("dup-id") is None  # 两来源均不注册

    def test_non_package_dir_ignored(self, tmp_path):
        """无 SKILL.md 的目录（如 __pycache__/临时目录）不被视为包，不报错不注册。"""
        root = str(tmp_path / "skills")
        _sm_pkg(root, "real-sm")
        _write(os.path.join(root, "__junk__", "notes.txt"), "ignore me")
        reg = SkillRegistry(root)
        errors = reg.load()
        assert errors == {}, errors
        assert reg.get("real-sm") is not None
        assert reg.get("__junk__") is None

    def test_resource_symlink_escape_rejected(self, tmp_path):
        root = str(tmp_path / "skills")
        pkg = os.path.join(root, "esc-pkg")
        _write(os.path.join(pkg, "SKILL.md"), "# esc-pkg\n")
        _write(os.path.join(pkg, "workflow.json"), json.dumps({
            "id": "esc-pkg", "name": "e", "version": "1.0",
            "initial": "s", "states": {"s": {"final": True}}}))
        outside_dir = tmp_path / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "outside-secret.txt").write_text("secret", encoding="utf-8")
        os.makedirs(os.path.join(pkg, "references"), exist_ok=True)
        link = os.path.join(pkg, "references", "leak.txt")
        try:
            os.symlink(str(outside_dir / "outside-secret.txt"), link)
        except (OSError, NotImplementedError):
            # 无符号链接特权（如 WinError 1314）：改用目录联接（junction）
            # 模拟越界资源；os.walk 会下钻 junction，realpath 越界同样被拒绝。
            try:
                import _winapi

                _winapi.CreateJunction(str(outside_dir),
                                       os.path.join(pkg, "references", "leakdir"))
            except (OSError, NotImplementedError):
                pytest.skip("当前环境不支持符号链接或目录联接")
        reg = SkillRegistry(root)
        errors = reg.load()
        assert "esc-pkg" in errors
        assert any("越出包目录" in e for e in errors["esc-pkg"])
        assert reg.get("esc-pkg") is None


class TestVersionBinding:
    def _runtime(self, tmp_path):
        _sm_pkg(str(tmp_path / "skills"), "vb-sm")
        reg = SkillRegistry(str(tmp_path / "skills"))
        reg.load()
        repo = SkillRepository(sqlite3.connect(str(tmp_path / "v.db")))
        repo.ensure_schema()
        return SkillRuntime(reg, repo, SkillArbiter(repo)), reg

    def test_no_hot_switch_on_transition(self, tmp_path):
        rt, reg = self._runtime(tmp_path)
        inst = rt.start("C1", "vb-sm")
        reg.register({
            "id": "vb-sm", "name": "x", "version": "3.0",
            "initial": "s1", "states": {"s1": {"final": True}},
        })
        r = rt.transition(inst.instance_id, "e1", "done")
        assert not r["ok"] and r["error"] == "definition_version_mismatch"
        assert rt.repository.get_instance(inst.instance_id).state == "s1"

    def test_no_hot_switch_on_confirm(self, tmp_path):
        root = str(tmp_path / "skills")
        pkg = os.path.join(root, "vb2")
        _write(os.path.join(pkg, "SKILL.md"), "# vb2\n")
        _write(os.path.join(pkg, "workflow.json"), json.dumps({
            "id": "vb2", "name": "vb2", "version": "1.0",
            "initial": "s1",
            "states": {
                "s1": {"allowed_transitions": [
                    {"to": "s2", "guard": {"user_decision_equals": "go"}, "risky": True}]},
                "s2": {"final": True},
            },
        }))
        reg = SkillRegistry(str(tmp_path / "skills"))
        reg.load()
        repo = SkillRepository(sqlite3.connect(str(tmp_path / "v2.db")))
        repo.ensure_schema()
        rt = SkillRuntime(reg, repo, SkillArbiter(repo))
        inst = rt.start("C1", "vb2")
        r = rt.transition(inst.instance_id, "e1", "s2", user_decision="go")
        assert not r["ok"] and r.get("confirmation_required") is True
        reg.register({
            "id": "vb2", "name": "x", "version": "9.0",
            "initial": "s1",
            "states": {"s1": {"allowed_transitions": [
                {"to": "s2", "guard": {"user_decision_equals": "go"}, "risky": True}]},
                "s2": {"final": True}},
        })
        r = rt.confirm(inst.instance_id, "e3", "approved")
        assert not r["ok"] and r["error"] == "definition_version_mismatch"
        assert rt.repository.get_instance(inst.instance_id).status == "transition_pending"
