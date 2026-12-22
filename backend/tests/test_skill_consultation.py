"""Skill Package Runtime v1 P2：咨询子流程（创建/回答/取消/超时/幂等/终态，§7）。"""

from __future__ import annotations

import json
import os
import sqlite3
import time as _t

import pytest

from backend.skill_engine.arbiter import SkillArbiter
from backend.skill_engine.registry import SkillRegistry
from backend.skill_engine.repository import SkillRepository
from backend.skill_engine.runtime import SkillRuntime
from backend.skill_engine.service import (
    get_skill_service,
    init_skill_service,
    reset_skill_service,
)


def _write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _cons_pkg(root: str, skill_id: str = "cons-sm", enabled: bool = True,
              timeout: int = 0) -> str:
    pkg = os.path.join(root, skill_id)
    _write(os.path.join(pkg, "SKILL.md"),
           "---\nschema_version: skill-package.v1\n"
           "roles:\n  main:\n    label: 大哥\n  worker:\n    label: 临时工\n"
           "stages:\n  s1:\n    role: main\n    context: shared_main\n---\n\n"
           f"# {skill_id}\n\nversion: 1.0\n\n> 咨询测试包\n")
    wf: dict = {
        "id": skill_id, "name": skill_id, "version": "1.0", "description": "sm",
        "initial": "s1",
        "states": {"s1": {"allowed_transitions": [{"to": "done"}]},
                   "done": {"final": True}},
    }
    if enabled:
        wf["consultation"] = {
            "enabled": True, "allowed_roles": ["main", "worker"],
            "answer_role": "worker", "return": "caller_context",
            "max_depth": 1, "timeout_seconds": timeout,
        }
    _write(os.path.join(pkg, "workflow.json"), json.dumps(wf, ensure_ascii=False))
    return pkg


@pytest.fixture
def rt(tmp_path):
    _cons_pkg(str(tmp_path / "skills"), "cons-sm")
    _cons_pkg(str(tmp_path / "skills"), "nocons-sm", enabled=False)
    reg = SkillRegistry(str(tmp_path / "skills"))
    errors = reg.load()
    assert errors == {}, errors
    repo = SkillRepository(sqlite3.connect(str(tmp_path / "t.db")))
    repo.ensure_schema()
    return SkillRuntime(reg, repo, SkillArbiter(repo))


class TestCreateConsultation:
    def test_create_ok(self, rt):
        inst = rt.start("C1", "cons-sm")
        r = rt.create_consultation(inst.instance_id, "ev1", "这个字段是什么意思？")
        assert r["ok"] is True and r["status"] == "pending"
        assert r["answer_role"] == "worker" and r["caller_role"] == "main"
        assert r["caller_state"] == "s1"

    def test_disabled_consultation_rejected(self, rt):
        inst = rt.start("C1", "nocons-sm")
        r = rt.create_consultation(inst.instance_id, "ev1", "q")
        assert not r["ok"] and r["error"] == "consultation_disabled"

    def test_pending_exists_rejected(self, rt):
        inst = rt.start("C1", "cons-sm")
        assert rt.create_consultation(inst.instance_id, "ev1", "q1")["ok"]
        r = rt.create_consultation(inst.instance_id, "ev2", "q2")
        assert not r["ok"] and r["error"] == "consultation_pending_exists"

    def test_terminal_instance_rejected(self, rt):
        inst = rt.start("C1", "cons-sm")
        rt.transition(inst.instance_id, "e0", "done")
        r = rt.create_consultation(inst.instance_id, "ev1", "q")
        assert not r["ok"] and r["error"] == "instance_terminal"

    def test_answer_role_not_allowed(self, rt):
        inst = rt.start("C1", "cons-sm")
        r = rt.create_consultation(inst.instance_id, "ev1", "q", answer_role="ghost")
        assert not r["ok"] and r["error"] == "answer_role_not_allowed"

    def test_idempotent_create(self, rt):
        inst = rt.start("C1", "cons-sm")
        r1 = rt.create_consultation(inst.instance_id, "ev1", "q")
        r2 = rt.create_consultation(inst.instance_id, "ev1", "q")
        assert r2.get("duplicated") is True
        assert r2["consultation_id"] == r1["consultation_id"]


class TestAnswerConsultation:
    def test_answer_ok_and_resumed(self, rt):
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        r = rt.answer_consultation(c["consultation_id"], "ev2", "答案是 X")
        assert r["ok"] is True and r["resumed"] is True
        assert rt.repository.get_instance(inst.instance_id).state == "s1"

    def test_answer_idempotent_single_copy(self, rt):
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        rt.answer_consultation(c["consultation_id"], "ev2", "答案 A")
        r2 = rt.answer_consultation(c["consultation_id"], "ev3", "答案 B")
        assert r2.get("duplicated") is True
        assert r2["answer"] == "答案 A"

    def test_answer_role_mismatch(self, rt):
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        r = rt.answer_consultation(c["consultation_id"], "ev2", "ans",
                                   answer_role="main")
        assert not r["ok"] and r["error"] == "answer_role_mismatch"

    def test_terminal_caller_records_without_resume(self, rt):
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        rt.transition(inst.instance_id, "e0", "done")
        r = rt.answer_consultation(c["consultation_id"], "ev2", "迟到的回答")
        assert r["ok"] is True and r["resumed"] is False
        assert r["reason"] == "instance_terminal"

    def test_cancel_then_answer_rejected(self, rt):
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        assert rt.cancel_consultation(c["consultation_id"], "ev2", "不需要了")["ok"]
        r = rt.answer_consultation(c["consultation_id"], "ev3", "ans")
        assert not r["ok"] and r["error"] == "consultation_closed"


class TestTimeout:
    def test_expire_marks_timeout_with_audit(self, tmp_path):
        _cons_pkg(str(tmp_path / "skills"), "cons-sm", timeout=1800)
        reg = SkillRegistry(str(tmp_path / "skills"))
        reg.load()
        repo = SkillRepository(sqlite3.connect(str(tmp_path / "t.db")))
        repo.ensure_schema()
        rt = SkillRuntime(reg, repo, SkillArbiter(repo))
        inst = rt.start("C1", "cons-sm")
        c = rt.create_consultation(inst.instance_id, "ev1", "q")
        assert rt.expire_consultations() == []  # 未超时
        expired = rt.expire_consultations(now_ts=_t.time() + 3600)
        assert len(expired) == 1 and expired[0]["status"] == "timeout"
        assert repo.get_consultation(c["consultation_id"]).status == "timeout"
        evs = repo.list_events(inst.instance_id, limit=50)
        assert any("consultation_timeout" in e["guard_result"] for e in evs)


class TestChatAnswerPath:
    def test_answer_via_service(self, tmp_path):
        _cons_pkg(str(tmp_path / "skills"), "cons-sm", timeout=1800)
        conn = sqlite3.connect(str(tmp_path / "t.db"))
        init_skill_service(conn=conn, root_dir=str(tmp_path / "skills"),
                           user_dir=str(tmp_path / "u"),
                           state_file=str(tmp_path / "s.json"))
        try:
            svc = get_skill_service()
            inst = svc.runtime.start("C1", "cons-sm")
            svc.runtime.create_consultation(inst.instance_id, "ev1", "q")
            r = svc.answer_pending_consultation_by_conv("C1", "用户补充的答案")
            assert r["ok"] is True and r["resumed"] is True
            r2 = svc.answer_pending_consultation_by_conv("C1", "again")
            assert not r2["ok"] and r2["error"] == "no_pending_consultation"
        finally:
            reset_skill_service()
            conn.close()
