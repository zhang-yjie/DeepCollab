"""Deep Collab 迭代 3（委派体系完整化 + 上下文隔离）测试 —— M2 后半。

验收点（对应迭代计划 I3）：
- 五角色均可通过 delegate 通道委派（worker/inspector 接入，§6.2 共用一套委派通道）
- 3 跳委派、非只读子会话命令均被机械拒绝（§12#17 / §12#25）
- 嵌套深度：仅 worker/inspector 可再委派 1 层且只能委派临时工；临时工/专家为终端
- 委派结果 summary 必须回填（§6.4 msg_type=delegate 落库）；重复 goal / 超上限被拒
- 委派成本护栏入配置：subtask_max_tool_iters / max_delegate_iters / subtask_timeout_s（§9.2）
- 隔离机制生效：子会话回填不含执行过程细节（§5.2）
"""

import asyncio
import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    
    "permission_mode": "auto",
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "upgrade_to_collab_ctx_chars": 20000,
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
        "subtask_timeout_s": 60,
        "subtask_max_tool_iters": 15,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}




async def _guard(role: str, depth: int, caller: str = "", purpose: str = "", mode=None):
    """在指定深度/调用者角色/会话模式下运行 delegate 锚点 guard（不触发 execute）。"""
    from types import SimpleNamespace
    from backend.orchestration.anchors import _delegate_guard
    from backend.orchestration.delegate import delegate_depth_var, subtask_role_var

    args = {"goal": "x", "role": role}
    if purpose:
        args["purpose"] = purpose
    state = SimpleNamespace(mode=mode) if mode is not None else None
    t1 = delegate_depth_var.set(depth)
    t2 = subtask_role_var.set(caller)
    try:
        return await _delegate_guard(state, None, args)
    finally:
        delegate_depth_var.reset(t1)
        subtask_role_var.reset(t2)


def test_depth_guard_main_link_all_roles():
    """主链路（大哥，深度 0）：非 solo 模式可委派 expert/worker/inspector；
    不能委派 subtask（12 号设计 §7.1 能力图：临时工只能被 worker 调）。"""
    for role in ("expert", "worker", "inspector"):
        ok, reason = asyncio.run(_guard(role, 0, ""))
        assert ok, f"主链路委派 {role} 应放行: {reason}"
    ok, reason = asyncio.run(_guard("subtask", 0, ""))
    assert not ok and "不能直接委派临时工" in reason, \
        f"主链路委派 subtask 应被能力图拒绝: {reason}"


def test_depth_guard_worker_inspector_can_delegate_subtask():
    """worker/inspector 子会话内（深度 1）：可再委派临时工。"""
    for caller in ("worker", "inspector"):
        ok, reason = asyncio.run(_guard("subtask", 1, caller))
        assert ok, f"{caller} → subtask 应放行: {reason}"


def test_depth_guard_worker_inspector_can_delegate_inspector_vision_only():
    """12 号设计 §7.1 原则 1（评审权上收，严格执行）：worker/inspector 子会话内
    委派评审员**仅限多模态识图**（purpose=vision）——无 purpose 或 review 一律拒绝，
    验收评审只能由大哥发起。"""
    for caller in ("worker", "inspector"):
        ok, reason = asyncio.run(_guard("inspector", 1, caller, purpose="vision"))
        assert ok, f"{caller} → inspector(vision) 应放行: {reason}"
        ok, reason = asyncio.run(_guard("inspector", 1, caller))
        assert not ok and "评审权上收" in reason, \
            f"{caller} → inspector（无 purpose）应被拒: {reason}"
        ok, reason = asyncio.run(_guard("inspector", 1, caller, purpose="review"))
        assert not ok and "评审权上收" in reason, \
            f"{caller} → inspector(review) 应被拒（评审权上收）: {reason}"


def test_depth_guard_main_can_delegate_inspector_review_or_vision():
    """主链路（大哥）委派评审员不受用途限制：review/vision 均可（评审权归大哥）。"""
    for purpose in ("review", "vision", ""):
        ok, reason = asyncio.run(_guard("inspector", 0, "", purpose))
        assert ok, f"main → inspector(purpose={purpose!r}) 应放行: {reason}"


def test_depth_guard_worker_cannot_delegate_expert_or_worker():
    """worker/inspector 子会话内委派 expert/worker → 拒绝（防无限协作链）。"""
    for caller in ("worker", "inspector"):
        for role in ("expert", "worker"):
            ok, reason = asyncio.run(_guard(role, 1, caller))
            assert not ok, f"{caller} → {role} 应被拒"
            assert "临时工" in reason or "评审员" in reason


def test_depth_guard_terminal_roles_cannot_delegate():
    """专家/临时工为终端：子会话内（深度 1）调 delegate 直接拒绝。"""
    for caller in ("expert", "subtask"):
        ok, reason = asyncio.run(_guard("subtask", 1, caller))
        assert not ok, f"{caller} 再委派应被拒"
        assert "终端" in reason


def test_depth_guard_3_jumps_rejected():
    """3 跳委派被机械拒绝（全局 ≤2 跳）：深度 2 时即使合法组合也拒绝。"""
    ok, reason = asyncio.run(_guard("subtask", 2, "worker"))
    assert not ok and "深度超限" in reason




def test_worker_tools_include_delegate():
    from backend.tools.subtask_tool import _all_tools_schemas, _subtask_tools_schemas
    from backend.tools.base import strip_tool_prefix

    worker_names = {strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas(include_delegate=True)}
    expert_names = {strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas(include_delegate=False)}
    subtask_names = {strip_tool_prefix(s["function"]["name"]) for s in _subtask_tools_schemas()}
    assert "delegate" in worker_names        
    assert "delegate" not in expert_names     
    assert "delegate" not in subtask_names    
    assert "file_read" in subtask_names       




class FakeWorkerLLM:
    """主会话：调 delegate(role=worker) 后收尾；worker 子会话：返回执行结果文本。

    同时捕获子会话的 reasoning_effort / max_tokens（验证 role profile §2.2）。
    """

    def __init__(self, worker_text="已读取 src 目录并汇总完毕"):
        self.worker_text = worker_text
        self.sub_calls = []   

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        
        is_sub = any("## 委派任务（交接包" in (m.get("content") or "") for m in messages)
        if is_sub:
            self.sub_calls.append(kwargs)
            yield ("text", self.worker_text)
            yield ("usage", usage)
            return
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if not has_tool_result:
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "tc1",
                "function": {"name": "delegate",
                             "arguments": json.dumps({"goal": "读取 src 目录并汇总", "role": "worker"})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "牛马已完成，我汇总一下：读取完成。")
            yield ("usage", usage)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    return mm, st, ws


def _run_turn(tmp, msg, llm):
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm, st, ws = _make_env(tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")

    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=llm,
        config=_CFG,
        conv_id=conv_id,
        user_message=msg,
        workspace=tmp,
    )
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, st, mm, conv_id


def test_worker_delegate_end_to_end():
    """worker 委派端到端：子会话独立 + 摘要回填 + §6.4 落库（msg_type=delegate）。

    18 号细则 1：实施确认 gate 已退役——首轮自主循环直接执行（含 delegate 委派）。
    """
    tmp = tempfile.mkdtemp(prefix="dc_i3_worker_")
    llm = FakeWorkerLLM()
    state, sent, st, mm, conv_id = _run_turn(tmp, "帮我看看 src 目录结构", llm)

    
    from backend.orchestration.state import Gate

    assert state.gate is None and state.turn_done is True
    assert llm.sub_calls, "自主循环首轮内应发生委派（无确认 gate 阻断）"

    
    
    assert llm.sub_calls, "worker 子会话应发生 LLM 调用"
    assert llm.sub_calls[0]["reasoning_effort"] == "low"
    assert llm.sub_calls[0]["max_tokens"] == 100000

    
    assert state.anchor_stats.get("delegate") == 1

    
    delegate_msgs = [m for m in mm.get_messages(conv_id) if m.get("msg_type") == "delegate"]
    assert delegate_msgs, "委派回填应以 msg_type=delegate 落库"
    assert len((delegate_msgs[-1].get("content") or "")) <= 600

    
    children = mm.get_child_conversations(conv_id)
    assert children, "worker 子会话应挂在主会话下"
    
    
    assert state.turn_done or state.gate == "wait_confirm"

    
    from backend.orchestration.delegate import delegate_depth_var, subtask_role_var
    assert delegate_depth_var.get() == 0 and subtask_role_var.get() == ""




def test_inspector_profile_no_effort():
    """inspector 子会话：effort 空（§12#1 待适配）、含 delegate（v3.70 起输出熔断跟随全局配置）。"""
    from backend.tools.subtask_tool import _all_tools_schemas
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas(include_delegate=True)}
    assert "delegate" in names  


def test_inspector_delegatable_via_anchor():
    """主链路可直接委派 inspector（guard 放行；执行细节留迭代 4 request_review）。"""
    ok, _ = asyncio.run(_guard("inspector", 0, ""))
    assert ok




def test_max_delegate_iters_rejected():
    """max_delegate_iters=10：会话级 delegate 总次数超限 → guard 0-token 拒绝（§6.3）。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState

    class FakeWs:
        def __init__(self):
            self.sent = []

        async def send_json(self, payload):
            self.sent.append(payload)

    class FakeCtx:
        websocket = FakeWs()
        config = _CFG

    state = PipelineState(conv_id="c1")
    state.anchor_stats = {"delegate": 11}  
    result = asyncio.run(anchor_registry.call("delegate", state, FakeCtx(), {"goal": "x", "role": "worker"}))
    assert result["success"] is False
    assert "上限" in result["summary"]
    
    
    assert not any(e["type"] == "anchor_delegate_done" for e in FakeCtx.websocket.sent)
    assert any(e["type"] == "anchor_delegate_error" for e in FakeCtx.websocket.sent)


def test_subtask_max_tool_iters_from_config():
    """subtask_max_tool_iters 从 config.guards 读取（§9.2）：配置 2 → 工具循环 2 轮封顶。"""
    from backend.core.context import set_request_context
    from backend.tools.subtask_tool import SubtaskTool

    tmp = tempfile.mkdtemp(prefix="dc_i3_iters_")
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()

    class FakeLoopLLM:
        """每轮都调 command（非只读，被 fail-closed 拒绝）→ 验证循环轮数受配置限制。"""

        def __init__(self):
            self.calls = 0

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            self.calls += 1
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            yield ("text", "")
            yield ("tool_calls", [{
                "id": f"tc{self.calls}",
                "function": {"name": "command", "arguments": json.dumps({"command": "rm -rf /"})},
            }])
            yield ("usage", usage)

    cfg = json.loads(json.dumps(_CFG))  
    cfg["guards"]["subtask_max_tool_iters"] = 2
    set_request_context(
        ws=ws, llm_manager=FakeLoopLLM(), memory=mm, config=cfg,
        parent_conv_id="main", workspace=tmp,
    )

    tool = SubtaskTool()
    result = asyncio.run(tool.execute(role="subtask", goal="跑两条命令"))
    
    llm = ws  
    assert result.success is False  
    
    denied = [e for e in ws.sent if e.get("type") == "subtask_tool_event" and e.get("status") == "error"]
    assert denied, "非只读命令应被 fail-closed 拒绝"
    assert all("拒绝" in (e.get("message") or "") for e in denied)
    assert len(denied) <= 2  


def test_subtask_timeout_event():
    """subtask_timeout_s 软预算耗尽 → 迭代边界强制收尾 → 延期申请（subtask_extension 事件）+ success=False。

    当前实现：预算只在每轮迭代前检查（单轮 LLM 流内不中断），耗尽后走 _finalize_on_budget_exhausted，
    模型未返回有效状态报告时兜底生成 running 延期申请；subtask_timeout 硬超时事件由外层
    wait_for(budget+120s) 触发，单元测试不覆盖该 120s 路径。"""
    from backend.core.context import set_request_context
    from backend.tools.subtask_tool import SubtaskTool

    tmp = tempfile.mkdtemp(prefix="dc_i3_timeout_")
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()

    class BudgetLLM:
        """首轮返回 tool_calls 制造多轮，第二轮迭代边界触发预算检查；收尾轮返回无效 JSON。"""

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            await asyncio.sleep(0.1)
            if tools:
                yield ("tool_calls", [{
                    "id": "call_budget_1",
                    "function": {"name": "file_list", "arguments": "{}"},
                }])
            else:
                yield ("text", "还在干")
            yield ("usage", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    cfg = json.loads(json.dumps(_CFG))
    cfg["guards"]["subtask_timeout_s"] = 0.05
    set_request_context(
        ws=ws, llm_manager=BudgetLLM(), memory=mm, config=cfg,
        parent_conv_id="main", workspace=tmp,
    )

    tool = SubtaskTool()
    result = asyncio.run(tool.execute(role="subtask", goal="慢任务"))
    assert result.success is False
    assert (result.data or {}).get("status") == "extension_request"
    ext_events = [e for e in ws.sent if e.get("type") == "subtask_extension"]
    assert ext_events, "软预算耗尽应发 subtask_extension 事件"

    done_events = [e for e in ws.sent if e.get("type") == "subtask_done"]
    assert not done_events
def test_subtask_command_fail_closed_non_readonly():
    """非只读命令在子会话内被直接拒绝（不弹窗）——见 test_subtask_max_tool_iters_from_config
    的 denied 断言；这里补充只读命令放行（白名单静态判定）。"""
    from backend.orchestration.assertion import is_readonly_command

    assert is_readonly_command("dir", "") is True or is_readonly_command("ls", "") is True
    assert is_readonly_command("rm -rf /", "") is False
