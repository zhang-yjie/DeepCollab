import asyncio
import tempfile

import backend.main as main
from backend.memory.store import MemoryManager
from backend.orchestration.state import PipelineState
from backend.orchestration.store import PipelineStore


def _setup(monkeypatch, tmpdir: str):
    memory = MemoryManager(data_dir=tmpdir)
    store = PipelineStore(memory.conn, memory.conn_lock)
    monkeypatch.setattr(main, "memory", memory)
    monkeypatch.setattr(main, "store", store)
    monkeypatch.setattr(main, "get_data_dir", lambda: tmpdir)
    monkeypatch.setattr(main, "load_config", lambda: {})
    return memory, store


def test_new_turn_reset_persists_turn_done_false(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-reset-1"
            memory.ensure_conversation(conv)
            st = PipelineState(conv_id=conv)
            st.turn_done = True
            st.mode = "solo"
            store.save(st)
            assert store.load(conv).turn_done is True

            state = store.load(conv)
            main._reset_turn_state_for_new_turn(conv, state)

            reloaded = store.load(conv)
            assert not reloaded.turn_done
            detail = asyncio.run(main.api_conversation_messages(conv, limit=10))
            assert detail["turn_done"] is False
            assert detail["turn_running"] is True
        finally:
            memory.conn.close()


def test_gate_state_not_reset_by_new_turn(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-gate-1"
            memory.ensure_conversation(conv)
            st = PipelineState(conv_id=conv)
            st.turn_done = True
            st.gate = "wait_confirm"
            store.save(st)

            state = store.load(conv)
            main._reset_turn_state_for_new_turn(conv, state)

            reloaded = store.load(conv)
            assert reloaded.turn_done is True
            assert reloaded.gate == "wait_confirm"
        finally:
            memory.conn.close()


def test_checkpoint_recovery_clears_stale_abort_and_persists(monkeypatch):
    from backend.orchestration.checkpoint import CheckpointManager

    monkeypatch.setattr(CheckpointManager, "pending_recovery", lambda self: {"version": 1})
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-ckpt-1"
            memory.ensure_conversation(conv)
            st = PipelineState(conv_id=conv)
            st.turn_done = True
            st.abort_reason = "disconnect"
            st.stop_requested = True
            store.save(st)

            state = store.load(conv)
            main._reset_turn_state_for_new_turn(conv, state)

            reloaded = store.load(conv)
            assert not reloaded.turn_done
            assert reloaded.abort_reason is None
            assert not reloaded.stop_requested
        finally:
            memory.conn.close()
