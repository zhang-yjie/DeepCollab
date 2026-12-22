"""v3.24：reset_role —— 解除角色锁定（协作面板角色区「重置」图标）。

用户点击角色 → set_role 锁定 solo + active_role；点击重置 → reset_role
把 active_role 复位 main；mode/plan_list 由下一轮 reset_for_new_turn 自然
清空，从头自动判档匹配模式（solo/plan/collab/explore）。
"""
import asyncio
import tempfile
import time

from backend.orchestration.state import PipelineState


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st


class FakeWsQueue:
    """队列型 ws（chat_fsm 主循环消费；队列空抛 WebSocketDisconnect 退出）。"""

    def __init__(self, msgs):
        self.queue = list(msgs)
        self.sent = []

    async def accept(self):
        pass

    async def receive_json(self):
        if self.queue:
            return self.queue.pop(0)
        from starlette.websockets import WebSocketDisconnect
        raise WebSocketDisconnect()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


def _install_main_singletons(monkeypatch, mm, st):
    import backend.main as main_mod
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)


def test_reset_role_unlocks_active_role(monkeypatch):
    """reset_role：active_role 复位 main + 推 collaborators_changed（高亮复位）。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_reset_role_")
    mm, st = _make_env(tmp)
    _install_main_singletons(monkeypatch, mm, st)

    
    state = PipelineState(conv_id="c1", started_at=int(time.time()),
                          mode="solo", active_role="expert")
    st.save(state)

    ws = FakeWsQueue([{"type": "reset_role", "conversation_id": "c1"}])
    asyncio.run(chat_fsm(ws))

    state2 = st.load("c1")
    assert state2.active_role == "main"
    
    
    assert state2.mode == "solo"
    assert state2.turn_done is False

    cc = next(e for e in ws.sent if e.get("type") == "collaborators_changed")
    
    assert cc.get("active_role") is None
    assert cc["collaborators"] == ["main"]
    
    md = next(e for e in ws.sent if e.get("type") == "mode_decided")
    assert md.get("mode") == "solo"


def test_reset_role_unknown_conv_errors(monkeypatch):
    """reset_role：会话不存在 → error 事件，不崩。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_reset_role_")
    mm, st = _make_env(tmp)
    _install_main_singletons(monkeypatch, mm, st)

    ws = FakeWsQueue([{"type": "reset_role", "conversation_id": "ghost"}])
    asyncio.run(chat_fsm(ws))

    err = next(e for e in ws.sent if e.get("type") == "error")
    assert "会话不存在" in err["content"]







def test_set_role_new_conv_ok(monkeypatch):
    """set_role：新建会话（无 pipeline_state）→ 正常锁定 solo + active_role，不报会话不存在。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_set_role_")
    mm, st = _make_env(tmp)
    _install_main_singletons(monkeypatch, mm, st)

    
    conv = mm.create_conversation(project_id=None)
    assert st.exists(conv["id"]) is False, "前置：新建会话不落编排状态"

    ws = FakeWsQueue([{"type": "set_role", "conversation_id": conv["id"], "role": "expert"}])
    asyncio.run(chat_fsm(ws))

    assert not [e for e in ws.sent if e.get("type") == "error"], f"不应报错: {ws.sent}"
    md = next(e for e in ws.sent if e.get("type") == "mode_decided")
    assert md.get("mode") == "solo"
    cc = next(e for e in ws.sent if e.get("type") == "collaborators_changed")
    assert cc.get("active_role") == "expert"
    state = st.load(conv["id"])
    assert state is not None and state.mode == "solo" and state.active_role == "expert"


def test_reset_role_new_conv_ok(monkeypatch):
    """reset_role：新建会话（无 pipeline_state）→ 正常复位 main + 恢复 collab，不报会话不存在。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_reset_role_")
    mm, st = _make_env(tmp)
    _install_main_singletons(monkeypatch, mm, st)

    conv = mm.create_conversation(project_id=None)
    assert st.exists(conv["id"]) is False, "前置：新建会话不落编排状态"

    ws = FakeWsQueue([{"type": "reset_role", "conversation_id": conv["id"]}])
    asyncio.run(chat_fsm(ws))

    assert not [e for e in ws.sent if e.get("type") == "error"], f"不应报错: {ws.sent}"
    state = st.load(conv["id"])
    assert state is not None
    assert state.active_role == "main" and state.mode == "solo" and state.turn_done is True
    cc = next(e for e in ws.sent if e.get("type") == "collaborators_changed")
    assert cc.get("active_role") is None


def test_set_role_unknown_conv_errors(monkeypatch):
    """set_role：会话不存在（conversations 表也无）→ error 事件，不崩。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_set_role_")
    mm, st = _make_env(tmp)
    _install_main_singletons(monkeypatch, mm, st)

    ws = FakeWsQueue([{"type": "set_role", "conversation_id": "ghost", "role": "expert"}])
    asyncio.run(chat_fsm(ws))

    err = next(e for e in ws.sent if e.get("type") == "error")
    assert "会话不存在" in err["content"]
