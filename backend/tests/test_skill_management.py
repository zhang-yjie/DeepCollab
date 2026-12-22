"""技能管理（设置-技能页签）后端测试：双源扫描/禁用持久化/REST 端点/删除守卫。"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3

import pytest

from backend.skill_engine.errors import SkillDisabledError
from backend.skill_engine.service import (
    init_skill_service,
    reset_skill_service,
    user_package_dir_guard,
)


def _sm_workflow(skill_id: str, name: str = "", description: str = "") -> dict:
    return {
        "id": skill_id,
        "name": name or skill_id,
        "version": "1.0",
        "description": description or f"{skill_id} 描述",
        "initial": "s0",
        "states": {
            "s0": {"allowed_transitions": [{"to": "done"}]},
            "done": {"final": True},
        },
    }


def _write_pkg(root, skill_id, name="", description="", workflow=None):
    pkg = root / skill_id
    pkg.mkdir(parents=True)
    (pkg / "SKILL.md").write_text(
        f"# {name or skill_id}\nversion: 1.0\n> {description or skill_id}\n",
        encoding="utf-8")
    if workflow is not None:
        (pkg / "workflow.json").write_text(
            json.dumps(workflow, ensure_ascii=False), encoding="utf-8")
    return pkg


@pytest.fixture
def env(tmp_path):
    builtin = tmp_path / "builtin_skills"
    user = tmp_path / "user_skills"
    builtin.mkdir()
    user.mkdir()
    _write_pkg(builtin, "b-sm", name="内置技能", description="内置描述",
               workflow=_sm_workflow("b-sm", "内置技能", "内置描述"))
    _write_pkg(user, "u-sm", name="用户技能", description="用户描述",
               workflow=_sm_workflow("u-sm", "用户技能", "用户描述"))
    conn = sqlite3.connect(str(tmp_path / "mgmt.db"))
    svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                             state_file=str(tmp_path / "skills_state.json"))
    yield svc, conn, tmp_path
    reset_skill_service()
    conn.close()


class TestDualSourceScan:
    def test_user_and_builtin_origins(self, env):
        svc, _, _ = env
        by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
        assert by_id["b-sm"]["origin"] == "builtin"
        assert by_id["u-sm"]["origin"] == "user"
        assert by_id["u-sm"]["name"] == "用户技能"
        assert by_id["u-sm"]["description"] == "用户描述"
        assert by_id["u-sm"]["kind"] == "state_machine"

    def test_cross_source_conflict_fail_closed(self, tmp_path):
        builtin = tmp_path / "b"
        user = tmp_path / "u"
        builtin.mkdir()
        user.mkdir()
        _write_pkg(builtin, "dup", workflow=_sm_workflow("dup"))
        _write_pkg(user, "dup", workflow=_sm_workflow("dup"))
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                                 state_file=str(tmp_path / "s.json"))
        try:
            assert svc.registry.get("dup") is None
            assert "dup" in svc.registry.errors()
            assert "dup" not in [s["id"] for s in svc.list_skills()["skills"]]
        finally:
            reset_skill_service()
            conn.close()

    def test_user_dir_missing_ok(self, tmp_path):
        builtin = tmp_path / "b"
        builtin.mkdir()
        _write_pkg(builtin, "b-sm", workflow=_sm_workflow("b-sm"))
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(builtin),
                                 user_dir=str(tmp_path / "nope"),
                                 state_file=str(tmp_path / "s.json"))
        try:
            assert svc.registry.get("b-sm") is not None
        finally:
            reset_skill_service()
            conn.close()


class TestDisableState:
    def test_disable_persisted_and_start_rejected(self, env):
        svc, _, tmp_path = env
        r = svc.set_enabled("u-sm", enabled=False)
        assert r["ok"] is True and r["disabled"] is True
        state = json.loads((tmp_path / "skills_state.json").read_text(encoding="utf-8"))
        assert state["disabled"] == ["u-sm"]
        with pytest.raises(SkillDisabledError):
            svc.runtime.start("conv1", "u-sm", {})
        assert svc.set_enabled("u-sm", enabled=True)["disabled"] is False
        assert svc.runtime.start("conv1", "u-sm", {}).skill_id == "u-sm"

    def test_disable_does_not_affect_active_instance(self, env):
        svc, _, _ = env
        inst = svc.runtime.start("conv2", "u-sm", {})
        assert svc.set_enabled("u-sm", enabled=False)["ok"] is True
        r = svc.runtime.transition(instance_id=inst.instance_id,
                                   event_id="e1", to="done")
        assert r.get("ok") is True and r.get("state") == "done"

    def test_corrupt_state_file_backed_up(self, tmp_path):
        builtin = tmp_path / "b"
        user = tmp_path / "u"
        builtin.mkdir()
        user.mkdir()
        _write_pkg(user, "u-sm", workflow=_sm_workflow("u-sm"))
        state_file = tmp_path / "skills_state.json"
        state_file.write_text("{not json", encoding="utf-8")
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                                 state_file=str(state_file))
        try:
            data = svc.list_skills()
            assert data["state_file_error"] != ""
            assert all(s["disabled"] is False for s in data["skills"])
            assert (tmp_path / "skills_state.json.bad").is_file()
            assert not state_file.exists()
        finally:
            reset_skill_service()
            conn.close()

    def test_reload_keeps_disabled(self, env):
        svc, _, _ = env
        svc.set_enabled("u-sm", enabled=False)
        svc.reload()
        by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
        assert by_id["u-sm"]["disabled"] is True

    def test_disabled_kept_when_skill_reappears(self, env):
        svc, _, tmp_path = env
        svc.set_enabled("u-sm", enabled=False)
        shutil.rmtree(tmp_path / "user_skills" / "u-sm")
        svc.reload()
        assert all(s["id"] != "u-sm" for s in svc.list_skills()["skills"])
        _write_pkg(tmp_path / "user_skills", "u-sm", name="用户技能",
                   description="用户描述",
                   workflow=_sm_workflow("u-sm", "用户技能", "用户描述"))
        svc.reload()
        by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
        assert by_id["u-sm"]["disabled"] is True

    def test_builtin_disabled_record_dropped(self, tmp_path):
        builtin = tmp_path / "builtin_skills"
        user = tmp_path / "user_skills"
        builtin.mkdir()
        user.mkdir()
        _write_pkg(builtin, "b-sm", workflow=_sm_workflow("b-sm"))
        _write_pkg(user, "u-sm", workflow=_sm_workflow("u-sm"))
        state_file = tmp_path / "skills_state.json"
        state_file.write_text(json.dumps({"disabled": ["b-sm", "u-sm", "ghost"]}),
                              encoding="utf-8")
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                                 state_file=str(state_file))
        try:
            by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
            assert by_id["b-sm"]["disabled"] is False
            assert by_id["u-sm"]["disabled"] is True
            assert svc.runtime.start("conv1", "b-sm", {}).skill_id == "b-sm"
            saved = json.loads(state_file.read_text(encoding="utf-8"))["disabled"]
            assert saved == ["ghost", "u-sm"]
        finally:
            reset_skill_service()
            conn.close()

    def test_builtin_set_enabled_still_rejected(self, env):
        svc, _, tmp_path = env
        r = svc.set_enabled("b-sm", enabled=False)
        assert r["ok"] is False and r["error"] == "builtin_readonly"
        assert svc.runtime.start("conv1", "b-sm", {}).skill_id == "b-sm"
        assert not (tmp_path / "skills_state.json").exists()

    def test_list_marks_active_instances(self, env):
        svc, _, _ = env
        svc.runtime.start("conv3", "u-sm", {})
        by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
        assert by_id["u-sm"]["active_instances"] == 1
        assert by_id["b-sm"]["active_instances"] == 0


class TestDeleteUserSkill:
    def test_delete_user_skill_removes_dir(self, env):
        svc, _, tmp_path = env
        pkg = tmp_path / "user_skills" / "u-sm"
        assert pkg.is_dir()
        assert svc.delete_user_skill("u-sm")["ok"] is True
        assert not pkg.exists()
        assert svc.registry.get("u-sm") is None
        assert "u-sm" not in [s["id"] for s in svc.list_skills()["skills"]]

    def test_delete_builtin_rejected(self, env):
        svc, _, _ = env
        r = svc.delete_user_skill("b-sm")
        assert r["ok"] is False and r["error"] == "builtin_readonly"

    def test_delete_unknown_rejected(self, env):
        svc, _, _ = env
        r = svc.delete_user_skill("nope")
        assert r["ok"] is False and r["error"] == "not_found"

    def test_load_failed_skill_state_and_delete_409(self, tmp_path):
        builtin = tmp_path / "b"
        user = tmp_path / "u"
        builtin.mkdir()
        user.mkdir()
        _write_pkg(builtin, "dup", workflow=_sm_workflow("dup"))
        _write_pkg(user, "dup", workflow=_sm_workflow("dup"))
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(builtin), user_dir=str(user),
                                 state_file=str(tmp_path / "s.json"))
        try:
            assert svc.set_enabled("dup", enabled=False)["error"] == "load_failed"
            assert svc.delete_user_skill("dup")["error"] == "load_failed"
        finally:
            reset_skill_service()
            conn.close()

    def test_junction_escape_rejected(self, tmp_path):
        import subprocess

        user = tmp_path / "u"
        user.mkdir()
        outside = tmp_path / "outside" / "s1"
        outside.mkdir(parents=True)
        (outside / "SKILL.md").write_text("# 越界技能\n", encoding="utf-8")
        (outside / "workflow.json").write_text(
            json.dumps(_sm_workflow("s1"), ensure_ascii=False), encoding="utf-8")
        link = user / "s1"
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(outside)],
            capture_output=True, text=True)
        if proc.returncode != 0 or not link.exists():
            pytest.skip("当前环境无法创建目录联接")
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(tmp_path / "missing_builtin"),
                                 user_dir=str(user),
                                 state_file=str(tmp_path / "s.json"))
        try:
            r = svc.delete_user_skill("s1")
            assert r["ok"] is False
            assert r["error"] in ("symlink_rejected", "package_dir_invalid")
            assert outside.is_dir()
        finally:
            reset_skill_service()
            conn.close()

    def test_delete_with_active_instance_rejected(self, env):
        svc, _, tmp_path = env
        inst = svc.runtime.start("conv4", "u-sm", {})
        stale = svc.runtime.start("conv-stale", "u-sm", {})
        r = svc.delete_user_skill("u-sm")
        assert r["ok"] is False and r["error"] == "active_instances"
        assert r["active_instances"] == 2
        assert {b["instance_id"] for b in r["blocking_instances"]} == {
            inst.instance_id, stale.instance_id}
        assert "skill_abort" in r["message"]
        assert (tmp_path / "user_skills" / "u-sm").is_dir()


class TestPackageDirGuard:
    def test_exact_match_allowed(self, tmp_path):
        user = tmp_path / "u"
        pkg = user / "s1"
        pkg.mkdir(parents=True)
        assert user_package_dir_guard(str(user), "s1", str(pkg)) == os.path.realpath(str(pkg))

    def test_outside_rejected(self, tmp_path):
        user = tmp_path / "u"
        other = tmp_path / "other" / "s1"
        other.mkdir(parents=True)
        assert user_package_dir_guard(str(user), "s1", str(other)) is None

    def test_wrong_name_rejected(self, tmp_path):
        user = tmp_path / "u"
        pkg = user / "other-id"
        pkg.mkdir(parents=True)
        assert user_package_dir_guard(str(user), "s1", str(pkg)) is None

    def test_empty_rejected(self, tmp_path):
        assert user_package_dir_guard(str(tmp_path), "s1", "") is None

    def test_symlink_escape_rejected(self, tmp_path):
        user = tmp_path / "u"
        user.mkdir()
        outside = tmp_path / "outside" / "s1"
        outside.mkdir(parents=True)
        link = user / "s1"
        try:
            os.symlink(str(outside), str(link), target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("当前环境无法创建符号链接")
        conn = sqlite3.connect(str(tmp_path / "c.db"))
        svc = init_skill_service(conn=conn, root_dir=str(tmp_path / "missing_builtin"),
                                 user_dir=str(user),
                                 state_file=str(tmp_path / "s.json"))
        try:
            r = svc.delete_user_skill("s1")
            assert r["ok"] is False
            assert r["error"] in ("symlink_rejected", "package_dir_invalid")
            assert outside.is_dir()
        finally:
            reset_skill_service()
            conn.close()


class TestRestEndpoints:
    def test_get_skills(self, env):
        from backend.main import api_skills_list

        data = asyncio.run(api_skills_list())
        assert data["ok"] is True
        assert {"b-sm", "u-sm"} <= {s["id"] for s in data["skills"]}

    def test_put_state_builtin_403_unknown_404(self, env):
        from backend.main import api_skills_set_state

        assert asyncio.run(api_skills_set_state("b-sm", {"enabled": False})).status_code == 403
        assert asyncio.run(api_skills_set_state("nope", {"enabled": False})).status_code == 404

    def test_put_state_user_ok(self, env):
        from backend.main import api_skills_set_state

        r = asyncio.run(api_skills_set_state("u-sm", {"enabled": False}))
        assert isinstance(r, dict) and r["ok"] is True
        assert r["disabled"] is True

    def test_delete_user_ok_and_builtin_403(self, env):
        from backend.main import api_skills_delete

        assert asyncio.run(api_skills_delete("b-sm")).status_code == 403
        r = asyncio.run(api_skills_delete("u-sm"))
        assert isinstance(r, dict) and r["ok"] is True

    def test_delete_with_active_instance_409(self, env):
        from backend.main import api_skills_delete

        svc, _, _ = env
        svc.runtime.start("conv5", "u-sm", {})
        assert asyncio.run(api_skills_delete("u-sm")).status_code == 409

    def test_reload_keeps_disabled(self, env):
        from backend.main import api_skills_reload

        svc, _, _ = env
        svc.set_enabled("u-sm", enabled=False)
        assert asyncio.run(api_skills_reload())["ok"] is True
        by_id = {s["id"]: s for s in svc.list_skills()["skills"]}
        assert by_id["u-sm"]["disabled"] is True
