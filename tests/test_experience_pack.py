"""经验包（data/experience）与「经验总结」技能（/exp）：路径、索引、注入、写权限、触发与收尾。"""

import asyncio
import os
import sqlite3
import types
from pathlib import Path

import pytest

from backend.core.context import fsm_state_var, memory_notes_cache_var, workspace_var
from backend.memory import experience
from backend.skill_engine.service import (
    get_skill_service,
    init_skill_service,
    reset_skill_service,
)

SKILL_ID = "experience-summary"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch, tmp_path):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path / "data"))
    os.makedirs(os.path.join(str(tmp_path), "ws"), exist_ok=True)
    token = workspace_var.set(os.path.join(str(tmp_path), "ws"))
    yield tmp_path
    workspace_var.reset(token)
    fsm_state_var.set(None)


@pytest.fixture
def svc(_isolated):
    conn = sqlite3.connect(str(_isolated / "t.db"))
    builtin = Path(__file__).resolve().parents[1] / "skills"
    init_skill_service(conn=conn, root_dir=str(builtin),
                       user_dir=str(_isolated / "user_skills"),
                       state_file=str(_isolated / "skills_state.json"))
    yield get_skill_service()
    reset_skill_service()
    conn.close()


def _write(rel, text):
    path = os.path.join(experience.get_experience_dir(), rel)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    return path


def _inject_notes():
    from backend.orchestration import fsm

    memory_notes_cache_var.set({})
    ctx = fsm.FsmContext(websocket=None, memory=None, llm_manager=None,
                         config={}, conv_id="c1", workspace="", project_info={})
    return fsm._inject_memory_notes(None, ctx)


def test_package_registers(svc):
    d = svc.registry.get(SKILL_ID)
    assert d is not None, svc.registry.errors()
    assert d.kind == "state_machine"
    assert d.triggers == ("/exp",)
    assert d.initial == "work"
    assert d.final_states() == frozenset({"done"})
    assert svc.registry.errors() == {}


def test_trigger_semantics(svc):
    assert svc.activate_by_trigger("C1", "/exp")["activated"] is True
    assert svc.activate_by_trigger("C2", "/EXP")["activated"] is True
    assert svc.activate_by_trigger("C3", "／exp")["activated"] is True
    r = svc.activate_by_trigger("C4", "/exp 只看数据库迁移部分")
    assert r["activated"] is True and r["state"] == "work"
    assert svc.activate_by_trigger("C5", "/expabc")["reason"] == "no_match"
    assert svc.activate_by_trigger("C6", "帮我总结经验")["reason"] == "no_match"


def test_activate_then_transition_to_done(svc):
    r = svc.activate_by_trigger("C1", "/exp")
    inst_id = r["instance_id"]
    inst = svc.runtime.repository.get_instance(inst_id)
    assert inst.state == "work" and inst.status == "active"
    bad = svc.runtime.transition(instance_id=inst_id, event_id="e-bad", to="nope")
    assert bad.get("ok") is False
    ok = svc.runtime.transition(instance_id=inst_id, event_id="e-done", to="done")
    assert ok.get("ok") is True and ok.get("status") == "done"
    assert svc.runtime.arbiter.route("C1") == "solo"


def test_instructions_render_placeholders(svc):
    from backend.skill_engine.state_machine_turn import read_skill_instructions

    text = read_skill_instructions(svc.registry.get(SKILL_ID))
    assert text
    assert "<EXPERIENCE_DIR>" not in text and "<EXPERIENCE_BACKUP_DIR>" not in text
    assert experience.get_experience_dir() in text
    assert experience.get_experience_backup_dir() in text
    assert "skill_transition" in text


def test_write_access_requires_active_skill(svc, monkeypatch):
    from backend.tools import file_tools

    exp_file = _write("a.md", "summary: A\nwhen: wa\n")
    backup_file = os.path.join(experience.get_experience_backup_dir(), "20260101-000000", "a.md")
    cfg_file = os.path.join(os.environ["SUPERGUY_DATA_DIR"], "config.json")
    asked = []

    async def deny(tool_name, display):
        asked.append(display)
        return False

    monkeypatch.setattr(file_tools, "request_external_access", deny)
    fsm_state_var.set(types.SimpleNamespace(conv_id="C1"))
    assert asyncio.run(file_tools._require_access(exp_file, exp_file, "file_read")) is not None
    assert asked == [exp_file]

    svc.activate_by_trigger("C1", "/exp")
    assert asyncio.run(file_tools._require_access(exp_file, exp_file, "file_read")) is None
    assert asyncio.run(file_tools._require_access(backup_file, backup_file, "file_read")) is None

    asked.clear()
    assert asyncio.run(file_tools._require_access(cfg_file, cfg_file, "file_read")) is not None
    assert asked == [cfg_file]


def test_path_guard_and_scan():
    inside = _write("a.md", "summary: 条目A\nwhen: 场景A\n\n## 做法\n- x\n")
    _write("_pending/candidate.md", "summary: 候选B\nwhen: 场景B\n")
    assert experience.is_experience_path(inside)
    assert experience.is_experience_path(
        os.path.join(experience.get_experience_backup_dir(), "20260101-000000", "a.md"))
    assert not experience.is_experience_path(
        os.path.join(experience.get_experience_dir(), "..", "config.json"))
    assert not experience.is_experience_path("")
    assert [e["rel"] for e in experience.scan_entries()] == ["a.md"]
    text = experience.load_index()
    assert "条目A" in text and "候选B" not in text and "_pending" not in text


def test_index_lists_all_entries_without_limit():
    for i in range(45):
        _write(f"bulk{i:02d}.md", f"summary: 批量{i}\nwhen: 场景{i}\n")
    text = experience.build_index()
    assert "另有" not in text and "已截断" not in text
    assert "bulk00.md" in text and "bulk44.md" in text
    assert len([ln for ln in text.splitlines() if ln.startswith("- ")]) == 45
    assert experience.load_index() == text


def test_injection_matches_index_file():
    _write("api/messages.md", "summary: 会话消息分页取全量\nwhen: 需要读全部消息\n")
    notes = _inject_notes()
    exp_notes = [n for n in notes if n.startswith("## 经验包索引")]
    assert len(exp_notes) == 1
    with open(experience.get_index_path(), "r", encoding="utf-8") as f:
        assert exp_notes[0].endswith(f.read())


def test_empty_library_injects_nothing():
    assert experience.build_index() == ""
    assert experience.load_index() == ""
    assert not os.path.isfile(experience.get_index_path())
    assert "经验包索引" not in "\n\n".join(_inject_notes())


def test_compress_hook_no_longer_harvests():
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=os.environ["SUPERGUY_DATA_DIR"])
    assert not hasattr(mm, "experience_extractor")
    assert not hasattr(mm, "_harvest_experience_candidates")
    mm.fact_extractor = None
    asyncio.run(mm._run_compress_hooks("conv-x", [
        {"id": 1, "role": "user", "content": "问"},
        {"id": 2, "role": "assistant", "content": "答"},
    ]))
    assert not os.path.isdir(os.path.join(experience.get_experience_dir(), "_pending"))
    mm.conn.close()


def test_reshape_endpoint_points_to_skill(monkeypatch):
    from backend import main

    sent = []

    async def fake_emit(ws, payload):
        sent.append(payload)

    monkeypatch.setattr(main, "emit", fake_emit)
    asyncio.run(main._handle_experience_reshape(None, {"conversation_id": "c1"}))
    assert sent[0]["type"] == "experience_reshape_result"
    assert sent[0]["success"] is False and "/exp" in sent[0]["reason"]


def test_config_has_no_experience_switch():
    from backend.config import load_config

    assert "experience_enabled" not in (load_config().get("context") or {})


def test_state_machine_turn_wires_skill_context(svc, monkeypatch):
    from backend.orchestration import fsm
    from backend.skill_engine.state_machine_turn import run_state_machine_turn

    captured = {}

    async def fake_step(state, ctx, store):
        captured["ctx"] = ctx

    monkeypatch.setattr(fsm, "step", fake_step)
    activated = svc.activate_by_trigger("C1", "/exp 只看数据库迁移部分")

    async def noop_emit(event):
        return None

    res = asyncio.run(run_state_machine_turn(
        "C1", "/exp 只看数据库迁移部分", noop_emit,
        state=types.SimpleNamespace(abort_reason=None), ctx=fsm.FsmContext(
            websocket=None, memory=None, llm_manager=None,
            config={}, conv_id="C1"),
        store=types.SimpleNamespace(), definition=svc.registry.get(SKILL_ID)))

    assert res["handled"] is True and res["ok"] is True
    ctx = captured["ctx"]
    assert ctx.skill_state == "work"
    assert ctx.skill_instance_id == activated["instance_id"]
    assert ctx.user_message == "/exp 只看数据库迁移部分"
    assert experience.get_experience_dir() in ctx.skill_instructions
    block = fsm._skill_context_block(ctx)
    assert activated["instance_id"] in block
    assert "当前状态：work" in block
    assert "done" in block
