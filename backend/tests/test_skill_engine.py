"""阶段 5：通用声明式 Skill 引擎测试（§十一 11 条 + 仲裁/级联/原子性）。"""

from __future__ import annotations

import json
import os
import sqlite3

import pytest

from backend.skill_engine import (SkillRegistry, SkillRepository, SkillArbiter,
                                  SkillRuntime, SkillInstance,
                                  SkillAlreadyActiveError, SkillNotFoundError,
                                  DuplicateEventError, InstanceNotFoundError)


INTENT_VERIFY = {
    "id": "intent-verify",
    "name": "意图核实",
    "version": "1.0",
    "description": "最小意图核实技能（阶段 5 通用引擎验证）。",
    "slots": [
        {"name": "goal", "label": "目标", "type": "string", "required": True},
        {"name": "object", "label": "对象", "type": "string", "required": True},
        {"name": "constraint", "label": "约束", "type": "string", "required": False},
        {"name": "boundary", "label": "边界", "type": "string", "required": False},
    ],
    "initial": "collecting",
    "states": {
        "collecting": {
            "allowed_transitions": [
                {"to": "verifying", "guard": {
                    "all": [{"slot_present": "goal"}, {"slot_present": "object"}]}},
                {"to": "aborted", "guard": {"user_decision_equals": "abort"}},
            ],
        },
        "verifying": {
            "allowed_transitions": [
                {"to": "executing", "guard": {"user_decision_equals": "confirm"}, "risky": True},
                {"to": "collecting", "guard": {"user_decision_equals": "correct"}},
                {"to": "aborted", "guard": {"user_decision_equals": "abort"}},
            ],
        },
        "executing": {
            "allowed_transitions": [
                {"to": "done", "guard": {"tool_result_success": "execute"}},
            ],
        },
        "aborted": {"final": True},
        "done": {"final": True},
    },
}


BAD_DEF = {
    "id": "bad-skill",
    "name": "坏技能",
    "version": "1.0",
    "initial": "missing",
    "states": {
        "a": {"allowed_transitions": [{"to": "nope"}]},
        "b": {"final": True},
    },
}


@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "skills_test.db")


@pytest.fixture
def repo(db_path):
    conn = sqlite3.connect(db_path)
    r = SkillRepository(conn)
    r.ensure_schema()
    yield r
    conn.close()


@pytest.fixture
def registry(tmp_path):
    reg = SkillRegistry(str(tmp_path / "skills"))
    return reg


def _write_json(dir_path, name, data):
    os.makedirs(dir_path, exist_ok=True)
    with open(os.path.join(dir_path, f"{name}.json"), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False)


@pytest.fixture
def runtime(repo, tmp_path):
    reg = SkillRegistry(str(tmp_path / "skills"))
    reg.register(INTENT_VERIFY)
    events = []
    rt = SkillRuntime(reg, repo, SkillArbiter(repo), publisher=events.append)
    rt.events = events
    return rt


def _start_iv(rt, conv="C1"):
    return rt.start(conv, "intent-verify", {"goal": "g", "object": "o"})


class TestDefinitionValidation:
    def test_bad_definition_rejected_others_ok(self, registry, tmp_path):
        d = str(tmp_path / "skills")
        _write_json(d, "intent-verify", INTENT_VERIFY)
        _write_json(d, "bad-skill", BAD_DEF)
        errors = registry.load()
        assert "bad-skill" in errors
        assert registry.get("bad-skill") is None
        assert registry.get("intent-verify") is not None

    def test_valid_registered_and_version(self, registry, tmp_path):
        _write_json(str(tmp_path / "skills"), "intent-verify", INTENT_VERIFY)
        registry.load()
        d = registry.get("intent-verify")
        assert d is not None and d.definition_version == "v1.0"
        assert "intent-verify" in [s.skill_id for s in registry.list()]
        assert set(registry.get("intent-verify").final_states()) == {"aborted", "done"}

    def test_unknown_guard_op_rejected(self, registry):
        data = dict(INTENT_VERIFY)
        data["id"] = "x-skill"
        data["states"] = {
            "s1": {"allowed_transitions": [{"to": "s2", "guard": {"magic_op": []}}]},
            "s2": {"final": True},
        }
        data["initial"] = "s1"
        definition, errs = registry.register(data)
        assert definition is None
        assert any("magic_op" in e for e in errs)


class TestEngine:
    def test_illegal_edge_rejected(self, runtime):
        inst = _start_iv(runtime)
        r = runtime.transition(inst.instance_id, "e1", "done")
        assert not r["ok"] and r["error"] == "illegal_transition"
        assert runtime.repository.get_instance(inst.instance_id).state == "collecting"

    def test_guard_rejected(self, runtime):
        inst = runtime.start("C1", "intent-verify", {})  # 无槽位
        r = runtime.transition(inst.instance_id, "e1", "verifying")
        assert not r["ok"] and r["error"] == "guard_failed"
        assert runtime.repository.get_instance(inst.instance_id).state == "collecting"

    def test_event_idempotent(self, runtime):
        inst = _start_iv(runtime)
        r1 = runtime.transition(inst.instance_id, "dup1", "verifying")
        assert r1["ok"]
        before = runtime.repository.get_instance(inst.instance_id)
        r2 = runtime.transition(inst.instance_id, "dup1", "verifying")
        assert r2.get("duplicated") is True
        after = runtime.repository.get_instance(inst.instance_id)
        assert after.revision == before.revision and after.turns == before.turns

    def test_revision_conflict(self, runtime):
        inst = _start_iv(runtime)
        r = runtime.transition(inst.instance_id, "e1", "verifying", expected_revision=99)
        assert not r["ok"] and r["error"] == "revision_conflict"
        assert runtime.repository.get_instance(inst.instance_id).state == "collecting"
        r2 = runtime.transition(inst.instance_id, "e2", "verifying", expected_revision=1)
        assert r2["ok"]

    def test_final_no_transition(self, runtime):
        inst = _start_iv(runtime)
        runtime.transition(inst.instance_id, "e1", "verifying")
        runtime.transition(inst.instance_id, "e2", "collecting", user_decision="correct")
        runtime.transition(inst.instance_id, "e3", "verifying")
        runtime.transition(inst.instance_id, "e4", "collecting", user_decision="correct")
        runtime.transition(inst.instance_id, "e5", "aborted", user_decision="abort")
        r = runtime.transition(inst.instance_id, "e6", "collecting")
        assert not r["ok"]
        assert runtime.repository.get_instance(inst.instance_id).status == "aborted"

    def test_minimal_skill_end_to_end(self, runtime):
        inst = _start_iv(runtime)
        assert inst.state == "collecting"
        r = runtime.transition(inst.instance_id, "e1", "verifying")
        assert r["ok"] and r["state"] == "verifying"
        r = runtime.transition(inst.instance_id, "e2", "executing",
                               user_decision="confirm")
        assert not r["ok"] and r.get("confirmation_required") is True
        pending = runtime.repository.get_instance(inst.instance_id)
        assert pending.status == "transition_pending"
        r = runtime.transition(inst.instance_id, "e2b", "executing", user_decision="confirm")
        assert not r["ok"] and r.get("confirmation_required") is True  # 未决确认
        r = runtime.confirm(inst.instance_id, "e3", "approved")
        assert r["ok"] and r["state"] == "executing"
        r = runtime.transition(inst.instance_id, "e4", "done",
                               payload={"tool_result": {"execute": True}})
        assert r["ok"] and r["state"] == "done" and r["status"] == "done"
        assert runtime.repository.get_instance(inst.instance_id).status == "done"

    def test_confirm_rejected_stays_source(self, runtime):
        inst = _start_iv(runtime)
        runtime.transition(inst.instance_id, "e1", "verifying")
        runtime.transition(inst.instance_id, "e2", "executing", user_decision="confirm")
        r = runtime.confirm(inst.instance_id, "e3", "rejected")
        assert r["ok"] and r["state"] == "verifying"
        assert runtime.repository.get_instance(inst.instance_id).status == "active"

    def test_restore_after_reopen(self, db_path):
        conn = sqlite3.connect(db_path)
        repo = SkillRepository(conn)
        repo.ensure_schema()
        reg = SkillRegistry("/nonexistent")
        reg.register(INTENT_VERIFY)
        rt = SkillRuntime(reg, repo, SkillArbiter(repo))
        inst = rt.start("C1", "intent-verify", {"goal": "g", "object": "o"})
        rt.transition(inst.instance_id, "e1", "verifying")
        conn.close()
        conn2 = sqlite3.connect(db_path)
        repo2 = SkillRepository(conn2)
        inst2 = repo2.get_instance(inst.instance_id)
        assert inst2 is not None
        assert inst2.state == "verifying"
        assert inst2.revision == 2 and inst2.last_event_id == "e1"
        conn2.close()

    def test_transaction_atomicity(self, repo, registry):
        # 事件写入失败（event_id 重复）时实例更新必须回滚
        rt = SkillRuntime(registry, repo, SkillArbiter(repo))
        registry.register(INTENT_VERIFY)
        inst = rt.start("C1", "intent-verify", {"goal": "g", "object": "o"})
        # 首次写入事件成功落库
        repo.save_instance(
            inst, expected_revision=1,
            event={"event_id": "dup-e1", "instance_id": inst.instance_id,
                   "conversation_id": "C1", "from_state": "collecting",
                   "to_state": "x", "guard_result": "accepted", "ts": ""})
        # 复用同一 event_id 再次写入（携带状态变更）→ 幂等键冲突，实例更新必须回滚
        mutated = SkillInstance(
            instance_id=inst.instance_id, conversation_id="C1",
            skill_id="intent-verify", definition_version="v1.0",
            state="verifying", slots={"goal": "g", "object": "o"},
            revision=2, last_event_id="dup-e1", status="active", turns=1,
            created_at=inst.created_at, updated_at="")
        with pytest.raises(DuplicateEventError):
            repo.save_instance(
                mutated, expected_revision=1,
                event={"event_id": "dup-e1", "instance_id": inst.instance_id,
                       "conversation_id": "C1", "from_state": "collecting",
                       "to_state": "verifying", "guard_result": "accepted", "ts": ""})
        after = repo.get_instance(inst.instance_id)
        assert after.state == "collecting" and after.revision == 1


class TestArbiter:
    def test_route_and_conflict(self, runtime):
        assert runtime.arbiter.route("C1") == "solo"
        inst = _start_iv(runtime)
        assert runtime.arbiter.route("C1") == "skill"
        with pytest.raises(SkillAlreadyActiveError) as exc:
            runtime.start("C1", "intent-verify")
        assert exc.value.skill_id == "intent-verify"
        assert runtime.arbiter.release("C1")
        assert runtime.arbiter.route("C1") == "solo"

    def test_unknown_skill_start(self, runtime):
        with pytest.raises(SkillNotFoundError):
            runtime.start("C1", "no-such-skill")
        assert runtime.arbiter.route("C1") == "solo"

    def test_delete_by_conv_cascade(self, runtime):
        inst1 = _start_iv(runtime, "C1")
        runtime.transition(inst1.instance_id, "e1", "verifying")
        inst2 = _start_iv(runtime, "C2")
        runtime.transition(inst2.instance_id, "e1", "verifying")
        n = runtime.repository.delete_by_conv("C1")
        assert n >= 1
        assert runtime.repository.get_instance(inst1.instance_id) is None
        assert runtime.repository.get_instance(inst2.instance_id) is not None
        assert runtime.arbiter.route("C1") == "solo"
        assert runtime.arbiter.route("C2") == "skill"

    def test_status_snapshot(self, runtime):
        inst = _start_iv(runtime)
        s = runtime.status("C1")
        assert s["active"] and s["state"] == "collecting"
        assert {"to": "verifying"} in s["transitions"]
        assert s["revision"] == 1
