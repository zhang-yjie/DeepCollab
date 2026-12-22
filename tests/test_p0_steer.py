# -*- coding: utf-8 -*-
"""v3.24 + v3.50：用户中途引导（steer）双路径。

思考/工具循环进行中用户 Enter 发送 steer（排队模式，默认）→ stop listener
入队标记 immediate=False——**本轮不注入**，turn 结束（done/abort/gate）后由
前端把残留待定条目作为新对话用户消息发送（后端队列随 turn 销毁自然丢弃）；
点击待定条目发 steer_interrupt（立即模式）→ 入队标记 immediate=True——
**不中断当前输出**，当前 LLM 轮/工具/子任务结束后的下一个 LLM 轮前注入为
「[用户中途引导] ...」user 消息；无工具/最后一轮流式期间到达 → 补一轮修正轮。

单测纯机械 / fake LLM，0 真实 API 调用。
"""
import asyncio
import tempfile
from collections import deque


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st


class _QueueWs:
    """队列型 ws：receive_json 从队列取（空则等待），send_json 收集。"""

    def __init__(self):
        self.queue = deque()
        self.sent = []

    async def receive_json(self):
        while not self.queue:
            await asyncio.sleep(0.01)
        return self.queue.popleft()

    async def send_json(self, payload):
        self.sent.append(payload)




def test_steer_listener_queues_content():
    from backend.orchestration.role_runner import start_stop_listener

    async def _run():
        ws = _QueueWs()
        cancel_event = asyncio.Event()
        steer_queue: asyncio.Queue = asyncio.Queue()
        task = start_stop_listener(ws, "c1", cancel_event, None, steer_queue)
        try:
            await asyncio.sleep(0.05)  
            ws.queue.append({"type": "steer", "conversation_id": "c1", "content": "别用 docker", "id": "steer-1"})
            ws.queue.append({"type": "steer", "conversation_id": "c1", "content": "  改用本地  "})
            
            ws.queue.append({"type": "steer", "conversation_id": "c2", "content": "别人的引导"})
            
            ws.queue.append({"type": "steer_interrupt", "conversation_id": "c1", "content": "立即改", "id": "steer-2"})
            await asyncio.sleep(0.15)
            got = []
            while not steer_queue.empty():
                got.append(steer_queue.get_nowait())
            assert got == [
                {"content": "别用 docker", "immediate": False, "id": "steer-1"},
                {"content": "改用本地", "immediate": False, "id": ""},
                {"content": "立即改", "immediate": True, "id": "steer-2"},
            ], f"排队/立即引导应按标记+id 入队，实际 {got}"
            assert cancel_event.is_set() is False, "steer/steer_interrupt 都不应置位 cancel（不中断当前输出）"
            
            ws.queue.append({"type": "steer", "conversation_id": "c1", "content": "  "})
            ws.queue.append({"type": "steer_interrupt", "conversation_id": "c1", "content": "  "})
            await asyncio.sleep(0.05)
            assert steer_queue.empty(), "空内容 steer 不应入队"
            
            busy = [e.get("message", "") for e in ws.sent if e.get("type") == "busy"]
            assert any("排队" in m for m in busy), f"排队引导应有 busy 反馈，实际 {busy}"
            assert any("当前思考/操作结束后注入" in m for m in busy), f"立即引导应有 busy 反馈，实际 {busy}"
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    asyncio.run(_run())




class _SteerLLM:
    """第一轮流式前 sleep（给测试推送 steer 的窗口）；记录每轮收到的 messages。"""

    def __init__(self, first_delay=0.3):
        self.first_delay = first_delay
        self.seen = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.seen.append([{k: v for k, v in m.items() if k != "images"} for m in messages])
        if len(self.seen) == 1 and self.first_delay:
            await asyncio.sleep(self.first_delay)
        yield ("text", "OK")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _all_seen_have_no_steer(llm) -> bool:
    """所有 LLM 轮都不含引导（排队模式本轮不注入的判据）。"""
    for msgs in llm.seen:
        joined = "\n".join(m.get("content", "") for m in msgs)
        if "[用户中途引导]" in joined:
            return False
    return True


def test_queued_steer_not_injected_this_turn():
    """排队 steer：流式期间到达 → 本轮**不**注入（所有 LLM 轮均无引导），turn 正常 done。

    残留引导由前端在 done/abort/gate 后转 chat 续轮（后端队列随 turn 销毁）。
    """
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    async def _run():
        tmp = tempfile.mkdtemp(prefix="dc_steer_q_")
        mm, st = _make_env(tmp)
        conv = mm.create_conversation()
        conv_id = conv["id"]
        mm.ensure_conversation(conv_id)
        mm.add_message(conv_id, "user", "你好", msg_type="normal", source="direct", speaker="user")
        state = st.load(conv_id) or PipelineState(conv_id=conv_id)

        ws = _QueueWs()
        llm = _SteerLLM(first_delay=0.4)
        cfg = {
            "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
            "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
            "guards": {"max_tool_iters": 25},
        }
        ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                         conv_id=conv_id, user_message="你好", workspace=tmp)

        async def _push_steer():
            await asyncio.sleep(0.15)
            ws.queue.append({"type": "steer", "conversation_id": conv_id, "content": "别用 docker，改用本地"})

        push_task = asyncio.create_task(_push_steer())
        try:
            for _ in range(8):
                await step(state, ctx, st)
                if state.abort_reason:
                    break
                if state.gate:
                    
                    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                                     conv_id=conv_id, user_message="确认", workspace=tmp)
                    continue
                if any(e.get("type") == "done" for e in ws.sent):
                    break
        finally:
            push_task.cancel()
            try:
                await push_task
            except asyncio.CancelledError:
                pass

        
        assert llm.seen, "应有 LLM 轮"
        assert _all_seen_have_no_steer(llm), "排队引导本轮不应注入（等 turn 结束由前端转新对话）"
        
        assert not any(e.get("type") == "steer_consumed" for e in ws.sent), \
            "排队引导未注入不应推 steer_consumed（前端需保留条目供 done 后转 chat）"
        
        done = next(e for e in ws.sent if e.get("type") == "done")
        assert done["content"], "done 事件应输出收尾内容"

    asyncio.run(_run())


def test_steer_interrupt_injected_after_current_round():
    """立即引导（steer_interrupt）：不中断第一轮（完整输出），流式结束后补一轮带引导的修正轮。"""
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    async def _run():
        tmp = tempfile.mkdtemp(prefix="dc_steer_i_")
        mm, st = _make_env(tmp)
        conv = mm.create_conversation()
        conv_id = conv["id"]
        mm.ensure_conversation(conv_id)
        mm.add_message(conv_id, "user", "你好", msg_type="normal", source="direct", speaker="user")
        state = st.load(conv_id) or PipelineState(conv_id=conv_id)

        ws = _QueueWs()
        llm = _SteerLLM(first_delay=0.4)
        cfg = {
            "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
            "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1"}],
            "guards": {"max_tool_iters": 25},
        }
        ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                         conv_id=conv_id, user_message="你好", workspace=tmp)

        async def _push_interrupt():
            await asyncio.sleep(0.15)
            ws.queue.append({"type": "steer_interrupt", "conversation_id": conv_id,
                             "content": "改用本地环境", "id": "steer-i1"})

        push_task = asyncio.create_task(_push_interrupt())
        try:
            for _ in range(8):
                await step(state, ctx, st)
                if state.abort_reason:
                    break
                if state.gate:
                    
                    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                                     conv_id=conv_id, user_message="确认", workspace=tmp)
                    continue
                if any(e.get("type") == "done" for e in ws.sent):
                    break
        finally:
            push_task.cancel()
            try:
                await push_task
            except asyncio.CancelledError:
                pass

        
        assert len(llm.seen) >= 2, f"应立即模式补一轮修正轮，实际 {len(llm.seen)} 轮"
        joined0 = "\n".join(m.get("content", "") for m in llm.seen[0])
        assert "[用户中途引导]" not in joined0, "第一轮（当前轮）不应含引导（不中断、等其自然结束）"
        joined1 = "\n".join(m.get("content", "") for m in llm.seen[1])
        assert "[用户中途引导] 改用本地环境" in joined1, f"第二轮应含引导，实际: {joined1}"
        
        consumed = [e for e in ws.sent if e.get("type") == "steer_consumed"]
        assert consumed, "注入后应推 steer_consumed"
        assert consumed[0].get("id") == "steer-i1", f"steer_consumed 应带条目 id，实际 {consumed[0]}"
        
        done = next(e for e in ws.sent if e.get("type") == "done")
        assert "已停止生成" not in done["content"], "立即引导不应按停止处理"
        assert done["content"].strip() != "", f"done 应有输出，实际: {done['content']!r}"
        assert not any(e.get("type") == "pipeline_abort" for e in ws.sent)

    asyncio.run(_run())
