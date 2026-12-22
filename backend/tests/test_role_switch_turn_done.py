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


def test_set_role_keeps_turn_done_and_not_running(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-role-keeps-done"
            memory.ensure_conversation(conv)
            st = PipelineState(conv_id=conv)
            st.turn_done = True
            st.mode = "solo"
            store.save(st)

            asyncio.run(main._handle_set_role(None, {"conversation_id": conv, "role": "inspector"}))

            reloaded = store.load(conv)
            assert reloaded.turn_done is True
            assert reloaded.active_role == "inspector"
            assert reloaded.role_locked is True
            assert reloaded.mode == "solo"
            assert reloaded.abort_reason is None

            detail = asyncio.run(main.api_conversation_messages(conv, limit=10))
            assert detail["turn_done"] is True
            assert detail["turn_running"] is False
        finally:
            memory.conn.close()


def test_set_role_creates_state_with_turn_done_true(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-role-new-state"
            memory.ensure_conversation(conv)
            assert store.exists(conv) is False

            asyncio.run(main._handle_set_role(None, {"conversation_id": conv, "role": "expert"}))

            reloaded = store.load(conv)
            assert reloaded is not None
            assert reloaded.turn_done is True
            assert reloaded.active_role == "expert"

            detail = asyncio.run(main.api_conversation_messages(conv, limit=10))
            assert detail["turn_running"] is False
        finally:
            memory.conn.close()


def test_reset_role_keeps_turn_done(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-role-reset"
            memory.ensure_conversation(conv)
            st = PipelineState(conv_id=conv)
            st.turn_done = True
            st.active_role = "inspector"
            st.role_locked = True
            store.save(st)

            asyncio.run(main._handle_reset_role(None, {"conversation_id": conv}))

            reloaded = store.load(conv)
            assert reloaded.turn_done is True
            assert reloaded.active_role == "main"
            assert reloaded.role_locked is False

            detail = asyncio.run(main.api_conversation_messages(conv, limit=10))
            assert detail["turn_running"] is False
        finally:
            memory.conn.close()


def test_reset_stale_running_states_only_fixes_residual(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            def mk(conv: str, *, turn_done: bool = False, gate: str | None = None, abort: str | None = None):
                memory.ensure_conversation(conv)
                st = PipelineState(conv_id=conv)
                st.turn_done = turn_done
                st.gate = gate
                st.abort_reason = abort
                store.save(st)

            mk("conv-stale")
            mk("conv-gate", gate="wait_confirm")
            mk("conv-abort", abort="llm_error")
            mk("conv-pending")
            mk("conv-done", turn_done=True)

            fixed = main._reset_stale_running_states({"conv-pending"})

            assert fixed == ["conv-stale"]
            stale = store.load("conv-stale")
            assert stale.abort_reason == "disconnect"
            assert stale.turn_done is False
            assert store.load("conv-gate").gate == "wait_confirm"
            assert store.load("conv-gate").abort_reason is None
            assert store.load("conv-abort").abort_reason == "llm_error"
            assert store.load("conv-pending").abort_reason is None
            assert store.load("conv-done").abort_reason is None
            assert store.load("conv-done").turn_done is True

            detail = asyncio.run(main.api_conversation_messages("conv-stale", limit=10))
            assert detail["turn_running"] is False
        finally:
            memory.conn.close()


def test_set_role_rejects_unknown_role(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            conv = "conv-role-unknown"
            memory.ensure_conversation(conv)

            asyncio.run(main._handle_set_role(None, {"conversation_id": conv, "role": "nobody"}))

            assert store.exists(conv) is False
        finally:
            memory.conn.close()


def test_set_role_missing_conversation_writes_nothing(monkeypatch):
    with tempfile.TemporaryDirectory() as d:
        memory, store = _setup(monkeypatch, d)
        try:
            asyncio.run(main._handle_set_role(None, {"conversation_id": "conv-not-exist", "role": "main"}))
            assert store.exists("conv-not-exist") is False
        finally:
            memory.conn.close()
