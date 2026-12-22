"""speaker 角色归属机制（2026-08-10）验收测试。

验收点：
- resolve_at_role：@角色 前缀解析——中文名/英文 key 命中（含 main）、剥离前缀与
  后续标点、纯「@角色」兜底、非开头 @ / 未知角色 / 普通消息不命中
- _history_messages：历史注入按 viewer_role 视角标注【角色名】——大哥视角看
  其他角色带标记、角色视角看自己无标记看大哥带【大哥】；旧数据（无 speaker）
  不加标记；user 消息不加标记
- record_backfill：委派回填落库带 speaker=role，历史注入带【角色名】标记
- chat 消息 @角色（v3.64）：锁定 active_role + 剥离前缀落库 + 推事件（端到端）

单测纯机械，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile
from types import SimpleNamespace

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.memory.store import MemoryManager  # noqa: E402




def test_resolve_at_role_hits():
    from backend.orchestration.fsm import resolve_at_role

    cases = [
        ("@专家 帮我看看这个方案", "expert", "帮我看看这个方案"),
        ("@牛马：读一下这个文件", "worker", "读一下这个文件"),
        ("@临时工，查一下资料", "subtask", "查一下资料"),
        ("@评审员 检查一下交付物", "inspector", "检查一下交付物"),
        ("@大哥 你来干这个活", "main", "你来干这个活"),
        ("@expert 分析一下", "expert", "分析一下"),
        ("@worker", "worker", ""),
        ("@评审员", "inspector", ""),
        ("@专家\n\n看代码", "expert", "看代码"),
        ("@牛马。执行", "worker", "执行"),
    ]
    for text, want_role, want_rest in cases:
        role, rest = resolve_at_role(text)
        assert role == want_role, f"{text!r} → role={role!r}，期望 {want_role!r}"
        assert rest == want_rest, f"{text!r} → rest={rest!r}，期望 {want_rest!r}"


def test_resolve_at_role_misses():
    from backend.orchestration.fsm import resolve_at_role

    cases = [
        "今天天气怎么样",
        "帮我看看@专家 这段代码",      
        "@大师 分析一下",              
        "@ 专家 分析",                 
        "大家好",                       
        "",
    ]
    for text in cases:
        role, rest = resolve_at_role(text)
        assert role is None, f"{text!r} → role={role!r}，期望 None"
        assert rest == text, f"{text!r} → rest={rest!r}，期望原文"




def _at_role_env(tmp):
    from backend.orchestration.store import PipelineStore
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st


class _AtWs:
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


class _AtFakeLLM:
    """流式 LLM 假件：一轮返回文本即收（@ 锁定后 turn 尽快结束）。"""

    def __init__(self, text="已完成。"):
        self.text = text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None,
                                     **kwargs):
        yield ("text", self.text)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _run_at_chat(monkeypatch, tmp, content):
    import backend.main as main_mod
    from backend.main import chat_fsm
    mm, st = _at_role_env(tmp)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _AtFakeLLM())
    conv_id = mm.create_conversation()["id"]
    ws = _AtWs([{"type": "chat", "conversation_id": conv_id, "content": content}])
    asyncio.run(chat_fsm(ws))
    return mm, st, ws, conv_id


def test_at_role_locks_and_strips(monkeypatch):
    """「@牛马 读一下文件」→ active_role=worker + 剥离前缀落库 + 推锁定事件。"""
    tmp = tempfile.mkdtemp(prefix="dc_at_role_")
    mm, st, ws, conv_id = _run_at_chat(monkeypatch, tmp, "@牛马 读一下 config 文件")
    try:
        state = st.load(conv_id)
        assert state.active_role == "worker", f"应锁定 worker，实际 {state.active_role}"
        rows = mm.get_recent_messages(conv_id, tail=20)
        user_msgs = [m for m in rows if m["role"] == "user" and m["msg_type"] == "normal"]
        assert user_msgs and user_msgs[-1]["content"] == "读一下 config 文件", \
            f"落库应为剥离后文本，实际 {[m['content'] for m in user_msgs]}"
        md = [e for e in ws.sent if e.get("type") == "mode_decided"]
        assert md and md[-1]["mode"] == "solo", f"应推 mode_decided(solo)，实际 {md}"
        cc = [e for e in ws.sent if e.get("type") == "collaborators_changed"]
        assert cc and cc[-1]["active_role"] == "worker", f"应推 collaborators_changed(worker)，实际 {cc}"
    finally:
        mm.conn.close()


def test_at_role_bare_defaults_start_execute(monkeypatch):
    """纯「@专家」→ 兜底「开始执行」+ active_role=expert。"""
    tmp = tempfile.mkdtemp(prefix="dc_at_role_")
    mm, st, ws, conv_id = _run_at_chat(monkeypatch, tmp, "@专家")
    try:
        state = st.load(conv_id)
        assert state.active_role == "expert", f"应锁定 expert，实际 {state.active_role}"
        rows = mm.get_recent_messages(conv_id, tail=20)
        user_msgs = [m for m in rows if m["role"] == "user" and m["msg_type"] == "normal"]
        assert user_msgs and user_msgs[-1]["content"] == "开始执行", \
            f"纯 @角色 应兜底「开始执行」，实际 {[m['content'] for m in user_msgs]}"
    finally:
        mm.conn.close()


def test_plain_message_does_not_lock(monkeypatch):
    """普通消息不触发锁定（active_role 保持 main、消息原文落库）。"""
    tmp = tempfile.mkdtemp(prefix="dc_at_role_")
    mm, st, ws, conv_id = _run_at_chat(monkeypatch, tmp, "帮我看看这个方案")
    try:
        state = st.load(conv_id)
        assert state.active_role == "main", f"普通消息不应锁定，实际 {state.active_role}"
        rows = mm.get_recent_messages(conv_id, tail=20)
        user_msgs = [m for m in rows if m["role"] == "user" and m["msg_type"] == "normal"]
        assert user_msgs and user_msgs[-1]["content"] == "帮我看看这个方案", \
            f"普通消息应原文落库，实际 {[m['content'] for m in user_msgs]}"
    finally:
        mm.conn.close()




def _mk_ctx(mm, conv_id):
    return SimpleNamespace(memory=mm, config={}, conv_id=conv_id)


def _inject(mm, conv_id, viewer_role="main"):
    from backend.orchestration.fsm import _history_messages

    return _history_messages(SimpleNamespace(), _mk_ctx(mm, conv_id), viewer_role=viewer_role)


def test_history_speaker_marking():
    with tempfile.TemporaryDirectory() as tmp:
        mm = MemoryManager(data_dir=tmp)
        cid = mm.create_conversation()["id"]
        mm.ensure_conversation(cid)
        mm.add_message(cid, "user", "用户的话", msg_type="normal", source="direct", speaker="user")
        mm.add_message(cid, "assistant", "大哥的话", msg_type="normal", source="direct", speaker="main")
        mm.add_message(cid, "assistant", "专家的话", msg_type="normal", source="direct", speaker="expert")
        mm.add_message(cid, "assistant", "临时工的话", msg_type="normal", source="direct", speaker="subtask")

        
        out = _inject(mm, cid, viewer_role="main")
        assert out[0] == {"role": "user", "content": "用户的话"}
        assert out[1] == {"role": "assistant", "content": "大哥的话"}
        assert out[2] == {"role": "other_assistant", "content": "【协作角色「专家」发言（非你所说）】\n专家的话"}
        assert out[3] == {"role": "other_assistant", "content": "【协作角色「临时工」发言（非你所说）】\n临时工的话"}

        
        out2 = _inject(mm, cid, viewer_role="expert")
        assert out2[1] == {"role": "other_assistant", "content": "【协作角色「大哥」发言（非你所说）】\n大哥的话"}
        assert out2[2] == {"role": "assistant", "content": "专家的话"}
        assert out2[3] == {"role": "other_assistant", "content": "【协作角色「临时工」发言（非你所说）】\n临时工的话"}
        mm.conn.close()


def test_history_legacy_no_speaker():
    """旧数据（speaker 为空）不加标记，向后兼容。"""
    with tempfile.TemporaryDirectory() as tmp:
        mm = MemoryManager(data_dir=tmp)
        cid = mm.create_conversation()["id"]
        mm.ensure_conversation(cid)
        mm.add_message(cid, "assistant", "旧消息", msg_type="normal", source="direct", speaker="")
        out = _inject(mm, cid, viewer_role="main")
        assert out == [{"role": "assistant", "content": "旧消息"}]
        mm.conn.close()




def test_record_backfill_speaker():
    from backend.orchestration.delegation import DelegateRecorder

    with tempfile.TemporaryDirectory() as tmp:
        mm = MemoryManager(data_dir=tmp)
        cid = mm.create_conversation()["id"]
        mm.ensure_conversation(cid)
        ctx = _mk_ctx(mm, cid)
        DelegateRecorder().record_backfill(SimpleNamespace(conv_id=cid), ctx, "worker 的委派摘要", "worker")

        rows = mm.get_recent_messages(cid, tail=40)
        assert len(rows) == 1
        assert rows[0]["role"] == "system"
        assert rows[0]["msg_type"] == "delegate"
        assert rows[0]["speaker"] == "worker"

        
        out = _inject(mm, cid, viewer_role="main")
        assert out[0]["role"] == "system"
        assert out[0]["content"].startswith("【协作角色「牛马」发言（非你所说）】\n")
        mm.conn.close()




def test_normalize_roles():
    from backend.llm.client import _normalize_roles

    msgs = [
        {"role": "system", "content": "系统指令"},
        {"role": "user", "content": "用户的话"},
        {"role": "assistant", "content": "自己的话"},
        {"role": "other_assistant", "content": "【协作角色「专家」发言（非你所说）】\n专家的话"},
        {"role": "tool", "content": "工具结果"},
    ]
    out = _normalize_roles(msgs)
    assert out[0] == {"role": "system", "content": "系统指令"}
    assert out[1] == {"role": "user", "content": "用户的话"}
    assert out[2] == {"role": "assistant", "content": "自己的话"}
    assert out[3] == {"role": "system", "content": "【协作角色「专家」发言（非你所说）】\n专家的话"}
    assert out[4] == {"role": "tool", "content": "工具结果"}
