# -*- coding: utf-8 -*-
import os
import sqlite3
import tempfile
from types import SimpleNamespace

from backend.core.context import config_var
from backend.memory.store import MemoryManager
from backend.orchestration.fsm import (
    FsmContext,
    _annotate_user_addressee,
    _history_messages,
    resolve_user_addressee,
)


class FakeMemory:
    def __init__(self, rows):
        self.rows = rows

    def get_recent_messages(self, conv_id, tail=40):
        return list(self.rows)


def _ctx(rows):
    return FsmContext(websocket=None, memory=FakeMemory(rows), llm_manager=None,
                      config={}, conv_id="c1")


def _rows():
    return [
        {"id": 1, "role": "user", "content": "大哥改的对吗", "msg_type": "normal",
         "speaker": "user", "addressee": "expert"},
        {"id": 2, "role": "assistant", "content": "改好了", "msg_type": "normal",
         "speaker": "expert", "addressee": ""},
    ]


def test_addressee_roundtrip_pyramid_on():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            m.ensure_conversation("c1")
            m.add_message("c1", "user", "对专家说", speaker="user", addressee="expert")
            rows = m.get_recent_messages("c1")
            assert rows and rows[-1]["addressee"] == "expert"
        finally:
            m.conn.close()


def test_addressee_roundtrip_pyramid_off():
    token = config_var.set({"context": {"summary_pyramid": False}})
    try:
        with tempfile.TemporaryDirectory() as d:
            m = MemoryManager(data_dir=d)
            try:
                m.ensure_conversation("c1")
                m.add_message("c1", "user", "对专家说", speaker="user", addressee="expert")
                rows = m.get_recent_messages("c1")
                assert rows and rows[-1]["addressee"] == "expert"
            finally:
                m.conn.close()
    finally:
        config_var.reset(token)


def test_addressee_defaults_empty():
    with tempfile.TemporaryDirectory() as d:
        m = MemoryManager(data_dir=d)
        try:
            m.ensure_conversation("c1")
            m.add_message("c1", "user", "普通消息")
            rows = m.get_recent_messages("c1")
            assert rows and rows[-1]["addressee"] == ""
        finally:
            m.conn.close()


def test_legacy_db_gets_addressee_column():
    with tempfile.TemporaryDirectory() as d:
        db = os.path.join(d, "chat.db")
        conn = sqlite3.connect(db)
        conn.executescript(
            "CREATE TABLE conversations ("
            "id TEXT PRIMARY KEY, title TEXT DEFAULT '', created_at TEXT NOT NULL,"
            "updated_at TEXT NOT NULL);"
            "CREATE TABLE messages ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, conversation_id TEXT NOT NULL,"
            "role TEXT NOT NULL, content TEXT NOT NULL,"
            "msg_type TEXT DEFAULT 'normal', source TEXT DEFAULT 'direct',"
            "created_at TEXT NOT NULL);"
        )
        conn.execute("INSERT INTO conversations (id, created_at, updated_at) VALUES ('c1','t','t')")
        conn.execute(
            "INSERT INTO messages (conversation_id, role, content, created_at)"
            " VALUES ('c1','user','旧消息','t')"
        )
        conn.commit()
        conn.close()

        m = MemoryManager(data_dir=d)
        try:
            cols = {r[1] for r in m.conn.execute("PRAGMA table_info(messages)").fetchall()}
            assert "addressee" in cols
            m.add_message("c1", "user", "新消息", addressee="expert")
            rows = m.get_recent_messages("c1")
            assert [r["addressee"] for r in rows] == ["", "expert"]
        finally:
            m.conn.close()


def test_resolve_user_addressee_prefers_at_role():
    assert resolve_user_addressee("expert", "main", False) == "expert"


def test_resolve_user_addressee_uses_locked_role():
    assert resolve_user_addressee("", "expert", True) == "expert"


def test_resolve_user_addressee_empty_without_lock():
    assert resolve_user_addressee("", "main", False) == ""


def test_history_marks_user_message_for_other_role():
    msgs = _history_messages(SimpleNamespace(), _ctx(_rows()), viewer_role="main")
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == "【历史消息：用户当时对「专家」说（非你所说，仅供背景参考）】\n大哥改的对吗"


def test_history_keeps_user_message_for_same_role():
    msgs = _history_messages(SimpleNamespace(), _ctx(_rows()), viewer_role="expert")
    assert msgs[0]["role"] == "user"
    assert msgs[0]["content"] == "大哥改的对吗"


def test_history_without_addressee_unchanged():
    rows = [{"id": 1, "role": "user", "content": "普通消息", "msg_type": "normal",
             "speaker": "user"}]
    msgs = _history_messages(SimpleNamespace(), _ctx(rows), viewer_role="main")
    assert msgs[0]["content"] == "普通消息"


def test_history_assistant_wrapping_unchanged():
    msgs = _history_messages(SimpleNamespace(), _ctx(_rows()), viewer_role="main")
    assert msgs[1]["role"] == "other_assistant"
    assert msgs[1]["content"] == "【协作角色「专家」发言（非你所说）】\n改好了"


def test_annotate_user_addressee_helper():
    assert _annotate_user_addressee("x", "") == "x"
    assert _annotate_user_addressee("x", "worker") == "【历史消息：用户当时对「牛马」说（非你所说，仅供背景参考）】\nx"


def test_strip_addressee_note_recovers_plain_text():
    from backend.orchestration.fsm import _strip_addressee_note

    assert _strip_addressee_note("普通消息") == "普通消息"
    assert _strip_addressee_note("") == ""
    assert _strip_addressee_note(
        "【历史消息：用户当时对「专家」说（非你所说，仅供背景参考）】\n正文内容") == "正文内容"


def _stub_fsm_injects(monkeypatch):
    from backend.orchestration import fsm

    for name in ("_inject_doc_front", "_inject_reading_notes", "_inject_memory_notes",
                 "_inject_source_index_hint", "_inject_platform_env_guide",
                 "_inject_apply_patch_reference"):
        monkeypatch.setattr(fsm, name, lambda *a, **k: "")


def test_current_user_message_never_marked_for_other_role(monkeypatch):
    from backend.orchestration import fsm

    _stub_fsm_injects(monkeypatch)
    ctx = _ctx([])
    ctx.user_message = "对照需求文档费用激励.md 评审实施计划.md"
    ctx.user_addressee = "expert"
    msgs = fsm.build_messages(SimpleNamespace(plan_list=[], gate=None), ctx,
                              role="main", persona="host", solo=True)
    user_msgs = [m for m in msgs if m.get("role") == "user"]
    assert user_msgs
    assert "非你所说" not in user_msgs[-1]["content"]
    assert "非对你说" not in user_msgs[-1]["content"]
    assert user_msgs[-1]["content"].endswith("对照需求文档费用激励.md 评审实施计划.md")


def test_history_duplicate_of_current_message_with_note_is_dropped(monkeypatch):
    from backend.orchestration import fsm

    _stub_fsm_injects(monkeypatch)
    rows = [{"id": 1, "role": "user", "content": "对照需求文档费用激励.md 评审实施计划.md",
             "msg_type": "normal", "speaker": "user", "addressee": "expert"}]
    ctx = _ctx(rows)
    ctx.user_message = "对照需求文档费用激励.md 评审实施计划.md"
    ctx.user_addressee = "main"
    msgs = fsm.build_messages(SimpleNamespace(plan_list=[], gate=None), ctx,
                              role="main", persona="host", solo=True)
    user_msgs = [m for m in msgs if m.get("role") == "user"]
    assert len(user_msgs) == 1
    assert "非你所说" not in user_msgs[0]["content"]
