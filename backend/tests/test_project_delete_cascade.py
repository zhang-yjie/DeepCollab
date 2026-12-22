from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from backend.memory.store import MemoryManager
from backend.orchestration.store import PipelineStore
from backend.skill_engine.repository import SkillRepository
from backend.trace import _TRACE_TABLE_SQL


def _iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime())


class Env:
    def __init__(self, tmp_path):
        self.mem = MemoryManager(data_dir=str(tmp_path / "data"))
        self.pstore = PipelineStore(self.mem.conn, self.mem.conn_lock)
        self.repo = SkillRepository(self.mem.conn, self.mem.conn_lock)
        self.repo.ensure_schema()
        self.mem.conn.executescript(_TRACE_TABLE_SQL)
        self.mem.conn.commit()
        self.calls: list[str] = []

    def bind_hook(self) -> None:
        def _on_deleted(conv_id: str) -> None:
            self.calls.append(conv_id)
            self.pstore.drop_conv_lock(conv_id)
            self.repo.delete_by_conv(conv_id)

        self.mem.on_conversation_deleted = _on_deleted

    def project(self, name: str, ws) -> dict:
        return self.mem.create_project(name, str(ws))

    def conv(self, conv_id: str, project_id=None, parent_id=None, skill: str = "") -> None:
        self.mem.conn.execute(
            "INSERT INTO conversations (id, title, scenario, parent_id, project_id, model,"
            " expertise, skill, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
            (conv_id, conv_id, "general", parent_id, project_id, "", "", skill, _iso(), _iso()),
        )
        self.mem.conn.commit()

    def seed(self, conv_id: str) -> None:
        self.mem.conn.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at) VALUES (?,?,?,?)",
            (conv_id, "user", "hi", _iso()),
        )
        self.mem.conn.execute(
            "INSERT OR REPLACE INTO pipeline_state (conv_id, updated_at) VALUES (?, ?)",
            (conv_id, 0),
        )
        self.mem.conn.execute(
            "INSERT INTO conversation_trace (conv_id, parent_conv_id, task_id, seq, ts, ev_ts,"
            " kind, payload_json) VALUES (?,?,?,?,?,?,?,?)",
            (conv_id, None, "t", 1, time.time(), None, "llm_request", "{}"),
        )
        self.mem.conn.commit()

    def skill_rows(self, conv_id: str) -> str:
        inst = f"inst-{conv_id}"
        self.mem.conn.execute(
            "INSERT INTO skill_instances (instance_id, conversation_id, skill_id,"
            " definition_version, state, status) VALUES (?,?,?,?,?,?)",
            (inst, conv_id, "demo-skill", "v1.0", "s1", "active"),
        )
        self.mem.conn.execute(
            "INSERT INTO skill_events (event_id, instance_id, conversation_id, from_state,"
            " to_state, guard_result) VALUES (?,?,?,?,?,?)",
            (f"ev-{conv_id}", inst, conv_id, "s0", "s1", "accepted"),
        )
        self.mem.conn.commit()
        return inst

    def count(self, sql: str, args=()) -> int:
        return int(self.mem.conn.execute(sql, args).fetchone()[0])

    def conv_rows(self, conv_id: str) -> int:
        return self.count("SELECT COUNT(*) FROM conversations WHERE id = ?", (conv_id,))

    def msg_rows(self, conv_id: str) -> int:
        return self.count("SELECT COUNT(*) FROM messages WHERE conversation_id = ?", (conv_id,))

    def state_rows(self, conv_id: str) -> int:
        return self.count("SELECT COUNT(*) FROM pipeline_state WHERE conv_id = ?", (conv_id,))

    def trace_rows(self, conv_id: str) -> int:
        return self.count(
            "SELECT COUNT(*) FROM conversation_trace WHERE conv_id = ?", (conv_id,)
        )

    def skill_inst_rows(self, conv_id: str) -> int:
        return self.count(
            "SELECT COUNT(*) FROM skill_instances WHERE conversation_id = ?", (conv_id,)
        )

    def skill_ev_rows(self, conv_id: str) -> int:
        return self.count(
            "SELECT COUNT(*) FROM skill_events WHERE conversation_id = ?", (conv_id,)
        )


def test_project_delete_cascade_tables(tmp_path):
    env = Env(tmp_path)
    env.bind_hook()
    p1 = env.project("P1", tmp_path / "ws1")
    p2 = env.project("P2", tmp_path / "ws2")
    for cid in ("C1", "C2"):
        env.conv(cid, p1["id"])
        env.seed(cid)
    env.conv("C3", p2["id"])
    env.seed("C3")
    env.conv("C4", None)
    env.seed("C4")

    env.mem.delete_project(p1["id"])

    for cid in ("C1", "C2"):
        assert env.conv_rows(cid) == 0
        assert env.msg_rows(cid) == 0
        assert env.state_rows(cid) == 0
        assert env.trace_rows(cid) == 0
    for cid in ("C3", "C4"):
        assert env.conv_rows(cid) == 1
        assert env.msg_rows(cid) == 1
        assert env.state_rows(cid) == 1
        assert env.trace_rows(cid) == 1
    assert env.mem.get_project(p1["id"]) is None
    assert [p["id"] for p in env.mem.list_projects()] == [p2["id"]]
    assert (
        env.count(
            "SELECT COUNT(*) FROM projects WHERE id = ? AND deleted_at IS NOT NULL",
            (p1["id"],),
        )
        == 1
    )


def test_delete_project_hook_child_cascade_and_locks(tmp_path):
    env = Env(tmp_path)
    env.bind_hook()
    p1 = env.project("P1", tmp_path / "ws1")
    env.conv("C1", p1["id"])
    env.conv("C1a", p1["id"], parent_id="C1")
    env.conv("C1o", p1["id"], parent_id="C1", skill="optimization")
    for cid in ("C1", "C1a", "C1o"):
        env.seed(cid)
        env.skill_rows(cid)
        env.pstore.get_conv_lock(cid)

    p2 = env.project("P2", tmp_path / "ws2")
    env.conv("C5", p2["id"])
    env.seed("C5")
    env.skill_rows("C5")
    env.pstore.get_conv_lock("C5")
    env.conv("C5a", None, parent_id="C5")
    env.seed("C5a")

    assert env.count("SELECT COUNT(*) FROM skill_instances") == 4
    env.mem.delete_project(p1["id"])

    assert sorted(env.calls) == ["C1", "C1a", "C1o"]
    for cid in ("C1", "C1a", "C1o"):
        assert env.conv_rows(cid) == 0
        assert env.msg_rows(cid) == 0
        assert env.trace_rows(cid) == 0
        assert env.skill_inst_rows(cid) == 0
        assert env.skill_ev_rows(cid) == 0
        assert cid not in env.pstore._conv_locks
    assert env.skill_inst_rows("C5") == 1
    assert env.conv_rows("C5") == 1
    assert "C5" in env.pstore._conv_locks

    env.calls.clear()
    env.mem.delete_project(p2["id"])
    assert sorted(env.calls) == ["C5", "C5a"]
    assert env.conv_rows("C5") == 0
    assert env.conv_rows("C5a") == 0
    assert env.skill_inst_rows("C5") == 0
    assert env.skill_ev_rows("C5") == 0
    assert "C5" not in env.pstore._conv_locks


def test_memory_layer_conv_lock_dicts_cleared(tmp_path):
    env = Env(tmp_path)
    p1 = env.project("P1", tmp_path / "ws1")
    env.conv("C1", p1["id"])
    keep = object()
    env.mem._compress_locks["C1"] = object()
    env.mem._scene_switch_locks["C1"] = object()
    env.mem._compress_locks["OTHER"] = keep

    env.mem.delete_project(p1["id"])

    assert "C1" not in env.mem._compress_locks
    assert "C1" not in env.mem._scene_switch_locks
    assert env.mem._compress_locks.get("OTHER") is keep

    env.conv("C9", None)
    env.mem._compress_locks["C9"] = object()
    env.mem._scene_switch_locks["C9"] = object()
    env.mem.delete_conversation("C9")
    assert "C9" not in env.mem._compress_locks
    assert "C9" not in env.mem._scene_switch_locks


def test_project_soft_delete_revive_keeps_facts(tmp_path):
    env = Env(tmp_path)
    p1 = env.project("P1", tmp_path / "ws1")
    env.conv("C1", p1["id"])
    env.mem.upsert_memory_item(p1["id"], "fact", "主题A", "内容A", scope="project")
    env.mem.upsert_memory_item(p1["id"], "fact", "主题B", "内容B", scope="project")
    assert len(env.mem.get_active_memory_items(p1["id"])) == 2
    assert env.mem.count_project_facts(p1["id"]) == 2

    env.mem.delete_project(p1["id"])

    assert env.mem.get_project(p1["id"]) is None
    assert env.mem.count_project_facts(p1["id"]) == 2
    assert env.count("SELECT COUNT(*) FROM memory_items WHERE project_id = ?", (p1["id"],)) == 2
    assert p1["id"] in [p["id"] for p in env.mem.list_deleted_projects()]
    assert len(env.mem.get_active_memory_items(p1["id"])) == 2

    again = env.mem.create_project("P1-again", str(tmp_path / "ws1"))
    assert again["revived"] is True
    assert again["id"] == p1["id"]
    assert len(env.mem.get_active_memory_items(p1["id"])) == 2

    other = env.mem.create_project("P3", str(tmp_path / "ws3"))
    assert other["id"] != p1["id"]
    assert env.mem.get_active_memory_items(other["id"]) == []
