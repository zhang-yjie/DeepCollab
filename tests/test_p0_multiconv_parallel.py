# -*- coding: utf-8 -*-
"""v3.7x：多会话并行（方案 B）——chat turn 后台任务化回归验证。

背景（2026-08-15 事故）：run_role_turn 的 stop listener 独占 WS receive，turn
期间其它会话的消息（chat/set_role 等）被静默丢弃——系统优化会话思考中，新项目
会话发消息无响应、指定角色无回推。

修复：chat_fsm 主循环保持唯一 receive 者，chat 消息经 asyncio.create_task 后台
执行（per-conv 锁保证同会话串行、异会话并行）；turn 控制句柄注册到连接级
turn_registry，主循环按 conversation_id 路由 stop/steer/steer_interrupt/
permission_response。

验证点：
1. 会话 A turn 进行中（LLM 挂起）→ 会话 B chat 立即开始处理并先完成（并行）；
2. A turn 进行中 → B 的 set_role 立即生效（collaborators_changed 不等 A done）；
3. A turn 进行中 → 对 A 的 stop 立即置位 cancel → A 中止（pipeline_abort(user)）；
4. A 被中止后无 done（中止语义不误推完成）。

单测纯机械 / fake LLM，0 真实 API 调用。
"""
import asyncio
import tempfile

from backend.memory.store import MemoryManager


class _QueueWs:
    """队列型 ws：receive_json 从队列取（空则等待，不抛断线——由测试取消收尾）。"""

    def __init__(self):
        self.queue = []
        self.sent = []

    async def accept(self):
        pass

    async def receive_json(self):
        while not self.queue:
            await asyncio.sleep(0.005)
        return self.queue.pop(0)

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


class _ParallelLLM:
    """按消息内容区分会话：含「挂起」→ 挂起至多 0.6s（监听 cancel_event，验证
    stop 路由）；否则立即返回（验证并行：B 不等 A）。"""

    def __init__(self):
        self.calls = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        last_user = ""
        for m in messages:
            if m.get("role") == "user" and m.get("content"):
                last_user = m["content"]
        self.calls.append(last_user)
        if "挂起" in last_user:
            for _ in range(60):
                if cancel_event is not None and cancel_event.is_set():
                    break
                await asyncio.sleep(0.01)
            yield ("text", "A 被中断")
        else:
            yield ("text", f"立即完成: {last_user}")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _idx(ws, type_, conv_id):
    """事件列表里第一个匹配 (type, conversation_id) 的下标；无 → -1。"""
    for i, e in enumerate(ws.sent):
        if e.get("type") == type_ and e.get("conversation_id") == conv_id:
            return i
    return -1


def test_multiconv_parallel_chat_and_set_role(monkeypatch):
    """A turn 挂起中：B chat 并行完成 + B set_role 立即生效 + stop A 立即中止。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_par_")
    mm = MemoryManager(data_dir=tmp)
    from backend.orchestration.store import PipelineStore

    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _ParallelLLM())

    conv_a = mm.create_conversation()["id"]
    conv_b = mm.create_conversation()["id"]
    ws = _QueueWs()

    async def _run():
        task = asyncio.create_task(chat_fsm(ws))
        try:
            await asyncio.sleep(0.05)  
            
            ws.queue.append({"type": "chat", "conversation_id": conv_a, "content": "挂起任务 A"})
            await asyncio.sleep(0.15)  
            
            ws.queue.append({"type": "set_role", "conversation_id": conv_b, "role": "expert"})
            await asyncio.sleep(0.03)
            
            ws.queue.append({"type": "chat", "conversation_id": conv_b, "content": "快速任务 B"})
            await asyncio.sleep(0.15)  
            
            ws.queue.append({"type": "stop", "conversation_id": conv_a})
            await asyncio.sleep(0.35)  
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    asyncio.run(_run())

    
    done_a = _idx(ws, "done", conv_a)
    done_b = _idx(ws, "done", conv_b)
    assert done_b >= 0, f"B 应正常完成（done），实际事件: {[e['type'] for e in ws.sent]}"
    assert done_a < 0, "A 被中止不应推 done（中止语义不误推完成）"
    
    cc_b = _idx(ws, "collaborators_changed", conv_b)
    assert cc_b >= 0, f"B set_role 应回推 collaborators_changed，实际: {[e['type'] for e in ws.sent]}"
    assert cc_b < done_b or done_b < 0, "B set_role 应在 B done 前生效"
    
    aborts = [e for e in ws.sent if e.get("type") == "pipeline_abort" and e.get("conversation_id") == conv_a]
    assert aborts, f"stop A 应推 pipeline_abort，实际: {[e['type'] for e in ws.sent]}"
    assert aborts[0].get("abort_reason") == "user", f"中止原因应 user，实际 {aborts[0]}"
    
    start_a = _idx(ws, "start", conv_a)
    start_b = _idx(ws, "start", conv_b)
    assert start_a >= 0 and start_b >= 0, f"两个会话都应有 start，实际: {[e['type'] for e in ws.sent]}"
    assert start_a < start_b, "A 先启动"


def test_same_conv_chats_serialized_by_lock(monkeypatch):
    """同会话两条 chat：per-conv 锁串行——第二条等第一条完成后再执行（不并行错乱）。

    验证任务化后同会话语义不回归：A1 挂起中发 A2 → A2 的 start 在 A1 的
    done 之后（锁排队），消息不丢、顺序不乱。
    """
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = tempfile.mkdtemp(prefix="dc_par_ser_")
    mm = MemoryManager(data_dir=tmp)
    from backend.orchestration.store import PipelineStore

    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _ParallelLLM())

    conv = mm.create_conversation()["id"]
    ws = _QueueWs()

    async def _run():
        task = asyncio.create_task(chat_fsm(ws))
        try:
            await asyncio.sleep(0.05)
            ws.queue.append({"type": "chat", "conversation_id": conv, "content": "挂起任务一"})
            await asyncio.sleep(0.15)
            
            ws.queue.append({"type": "chat", "conversation_id": conv, "content": "第二条消息"})
            await asyncio.sleep(1.0)  
        finally:
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    asyncio.run(_run())

    starts = [i for i, e in enumerate(ws.sent) if e.get("type") == "start" and e.get("conversation_id") == conv]
    dones = [i for i, e in enumerate(ws.sent) if e.get("type") == "done" and e.get("conversation_id") == conv]
    assert len(starts) == 2, f"两条消息都应有 start（不丢消息），实际 {len(starts)}"
    assert len(dones) == 2, f"两条消息都应有 done，实际 {len(dones)}"
    
    assert starts[1] > dones[0], f"同会话应串行（第二条 start 在第一条 done 后），事件序: {starts=} {dones=}"
    assert starts[0] < dones[0] < starts[1] < dones[1], f"严格串行序，事件序: {starts=} {dones=}"
