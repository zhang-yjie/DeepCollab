from __future__ import annotations

import asyncio
import os

import backend.main as main
from backend.core import temp_manifest as T
from backend.memory.store import MemoryManager
from backend.orchestration.state import PipelineState
from backend.orchestration.store import PipelineStore


def _setup(monkeypatch, data_dir: str):
    memory = MemoryManager(data_dir=data_dir)
    store = PipelineStore(memory.conn, memory.conn_lock)
    monkeypatch.setattr(main, "memory", memory)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "get_data_dir", lambda: data_dir)
    monkeypatch.setattr(main, "load_config", lambda: {})
    return memory, store


def _make_scope(ws: str, conv_id: str) -> str:
    root = os.path.join(ws, ".deepcollab", "temp", T.conv_scope(conv_id))
    turn = os.path.join(root, "turn")
    snap = os.path.join(root, "snapshot", "blobs", "ab")
    os.makedirs(turn, exist_ok=True)
    os.makedirs(snap, exist_ok=True)
    with open(os.path.join(turn, "probe.py"), "w", encoding="utf-8") as fh:
        fh.write("x = 1\n")
    with open(os.path.join(snap, "abcdef"), "wb") as fh:
        fh.write(b"x = 0\n")
    return root


def test_purge_removes_whole_conversation_scope(tmp_path):
    ws = str(tmp_path)
    root = _make_scope(ws, "conv-c1")
    removed = T.purge_conversation_temp(ws, "conv-c1")
    assert removed == 2
    assert not os.path.exists(root)


def test_purge_keeps_other_conversations(tmp_path):
    ws = str(tmp_path)
    keep = _make_scope(ws, "conv-c2")
    _make_scope(ws, "conv-c1")
    T.purge_conversation_temp(ws, "conv-c1")
    assert os.path.isdir(os.path.join(keep, "turn"))
    assert os.path.isdir(os.path.join(keep, "snapshot"))


def test_purge_leaves_skill_instance_scope_untouched(tmp_path):
    ws = str(tmp_path)
    inst = os.path.join(ws, ".deepcollab", "temp", "inst-abc", "snapshot")
    os.makedirs(inst, exist_ok=True)
    _make_scope(ws, "conv-c1")
    T.purge_conversation_temp(ws, "conv-c1")
    assert os.path.isdir(inst)


def test_purge_without_target_is_zero(tmp_path):
    assert T.purge_conversation_temp("", "conv-c1") == 0
    assert T.purge_conversation_temp(str(tmp_path), "conv-missing") == 0


def test_purge_allowed_only_when_normal_and_clean():
    clean = PipelineState(conv_id="c1")
    stopped = PipelineState(conv_id="c1")
    stopped.abort_reason = "user"
    stalled = PipelineState(conv_id="c1")
    stalled.stop_requested = True
    assert main._turn_temp_purge_allowed(True, clean) is True
    assert main._turn_temp_purge_allowed(True, None, clean) is True
    assert main._turn_temp_purge_allowed(False, clean) is False
    assert main._turn_temp_purge_allowed(True, stopped) is False
    assert main._turn_temp_purge_allowed(True, stalled) is False


def test_normal_end_purges_turn_temp(monkeypatch, tmp_path):
    ws = str(tmp_path)
    data = str(tmp_path / "data")
    os.makedirs(data, exist_ok=True)
    memory, store = _setup(monkeypatch, data)
    try:
        conv = "conv-normal-1"
        memory.ensure_conversation(conv)
        st = PipelineState(conv_id=conv)
        store.save(st)
        root = _make_scope(ws, conv)
        removed = asyncio.run(main._purge_normal_turn_temp(conv, ws, st))
        assert removed == 2
        assert not os.path.exists(root)
    finally:
        memory.conn.close()


def test_user_stop_keeps_turn_temp(monkeypatch, tmp_path):
    ws = str(tmp_path)
    data = str(tmp_path / "data")
    os.makedirs(data, exist_ok=True)
    memory, store = _setup(monkeypatch, data)
    try:
        conv = "conv-stop-1"
        memory.ensure_conversation(conv)
        st = PipelineState(conv_id=conv)
        st.abort_reason = "user"
        store.save(st)
        root = _make_scope(ws, conv)
        removed = asyncio.run(main._purge_normal_turn_temp(conv, ws, st))
        assert removed == 0
        assert os.path.isdir(os.path.join(root, "snapshot"))
    finally:
        memory.conn.close()


def test_stop_requested_in_db_keeps_turn_temp(monkeypatch, tmp_path):
    ws = str(tmp_path)
    data = str(tmp_path / "data")
    os.makedirs(data, exist_ok=True)
    memory, store = _setup(monkeypatch, data)
    try:
        conv = "conv-stop-2"
        memory.ensure_conversation(conv)
        persisted = PipelineState(conv_id=conv)
        persisted.stop_requested = True
        store.save(persisted)
        root = _make_scope(ws, conv)
        in_memory = PipelineState(conv_id=conv)
        removed = asyncio.run(main._purge_normal_turn_temp(conv, ws, in_memory))
        assert removed == 0
        assert os.path.isdir(os.path.join(root, "turn"))
    finally:
        memory.conn.close()


def test_missing_workspace_purges_nothing(monkeypatch, tmp_path):
    data = str(tmp_path / "data")
    os.makedirs(data, exist_ok=True)
    memory, store = _setup(monkeypatch, data)
    try:
        conv = "conv-nows-1"
        memory.ensure_conversation(conv)
        st = PipelineState(conv_id=conv)
        store.save(st)
        assert asyncio.run(main._purge_normal_turn_temp(conv, "", st)) == 0
    finally:
        memory.conn.close()
