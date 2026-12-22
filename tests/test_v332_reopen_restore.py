"""v3.32 回归：重开会话后「思考过程 / 流程」板块恢复。

背景：用户重开会话发现两个板块数据丢失，根因分两层——
1. 思考过程：消息落库时 reasoning_content 已持久化（fsm finish 带 thinking 落库），
   但 get_messages 的 SQL 漏查该列 → /api/conversations/{id}/messages 永远不带思维链；
2. 流程板块：pipeline_state 已落库 mode/active_role，但接口只返回 mode，
   前端只恢复 mode → 当前执行角色/步骤高亮丢失。
修复：get_messages 补查 reasoning_content；接口补返回 active_role。
"""
import tempfile

from conftest import api_headers


def test_get_messages_returns_reasoning_content():
    """get_messages 应返回 reasoning_content（此前 SQL 漏查，前端恢复后思考空白）。"""
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_v332_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "assistant", "汇报", msg_type="normal", source="direct",
                   speaker="main", reasoning_content="思考过程A")
    msgs = mm.get_messages(conv_id)
    assert msgs and msgs[0]["role"] == "assistant"
    assert msgs[0]["reasoning_content"] == "思考过程A", "get_messages 应带思维链"
    
    mm.add_message(conv_id, "user", "提问", msg_type="normal", source="direct", speaker="user")
    user_msg = [m for m in mm.get_messages(conv_id) if m["role"] == "user"][0]
    assert user_msg["reasoning_content"] == ""


def test_conversation_messages_api_returns_thinking_and_active_role():
    """/api/conversations/{id}/messages 应返回 messages.reasoning_content + active_role
    （前端重开会话恢复思考过程与流程板块的数据源）。"""
    from fastapi.testclient import TestClient

    import backend.main as main_mod
    from backend.memory.store import MemoryManager
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_v332_")
    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mm.add_message(conv_id, "user", "帮我写个工具", msg_type="normal", source="direct", speaker="user")
    mm.add_message(conv_id, "assistant", "汇报正文", msg_type="normal", source="direct",
                   speaker="main", reasoning_content="思考过程B")

    st = PipelineStore(mm.conn, mm.conn_lock)
    state = PipelineState(conv_id=conv_id, mode="collab", active_role="worker")
    st.save(state)

    main_mod.memory = mm
    main_mod.store = st
    client = TestClient(main_mod.app, headers=api_headers())
    r = client.get(f"/api/conversations/{conv_id}/messages")
    assert r.status_code == 200
    data = r.json()
    assert data["mode"] == "collab"
    assert data["active_role"] == "worker", "接口应返回 active_role（流程板块恢复）"
    asst = [m for m in data["messages"] if m["role"] == "assistant"]
    assert asst and asst[0]["reasoning_content"] == "思考过程B", "消息应带思维链（思考过程恢复）"
