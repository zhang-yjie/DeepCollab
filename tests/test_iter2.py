"""Deep Collab 迭代 2（计划模式 + 专家角色）测试 —— M2 前半。

验收点（对应迭代计划 I2）：
- 计划由专家（独立上下文子会话）产出，大哥上下文无讨论细节（§5.2 隔离检查点）
- 计划模式端到端：专家出计划 → 用户确认 → 大哥执行 → 汇报
- 专家工具列表无 delegate（§12#22）；委派深度 3 跳被拒（§12#17）
- 摘要回填 ≤600 字符（§5.2）；重复 goal 拒绝 + 硬收敛（§6.3）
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
        "subtask_timeout_s": 60,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}

EXPERT_JSON = (
    '{"requirement_confirm": "确认需求：完成一个可运行的登录接口。",'
    ' "plan_list": [{"id":1,"step":"拆解需求","verifiable":"需求清单"},'
    '{"id":2,"step":"实现接口","verifiable":"代码可运行"},{"id":3,"step":"验证","verifiable":"测试通过"}],'
    ' "assumptions": ["使用 FastAPI"]}'
)


class FakeLLM:
    """分流 fake：子会话（system 含「委派任务」）→ 专家 JSON；主会话 → 先调 delegate 后文本。"""

    def __init__(self, expert_json=EXPERT_JSON, final_text="计划要点已确认，请展示给用户"):
        self.expert_json = expert_json
        self.final_text = final_text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        is_sub = any("委派任务" in (m.get("content") or "") for m in messages)
        if is_sub:
            yield ("text", self.expert_json)
            yield ("usage", usage)
            return
        sys_texts = [m.get("content") or "" for m in messages if m.get("role") == "system"]
        joined_sys = "\n".join(sys_texts)
        
        
        
        if "## 需求澄清" in joined_sys or "## 意图确认" in joined_sys:
            yield ("text", "我理解需求：实现登录接口（含需求澄清结论）。")
            yield ("usage", usage)
            return
        if "## 计划制定" in joined_sys:
            yield ("text", self.expert_json)
            yield ("usage", usage)
            return
        
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        if not has_tool_result:
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "tc1",
                "function": {"name": "plan",
                             "arguments": json.dumps({"steps": [
                                 {"step": "拆解需求", "verifiable": "需求清单"},
                                 {"step": "实现接口", "verifiable": "代码可运行"},
                                 {"step": "验证", "verifiable": "测试通过"}]})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", self.final_text)
            yield ("usage", usage)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    return mm, st, ws


def _run_turn(tmp, msg, llm, images=(), files=(), conv_id=None):
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm, st, ws = _make_env(tmp)
    if conv_id is None:
        conv = mm.create_conversation()
        conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")

    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    if not state.gate:
        state.reset_for_new_turn()
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=llm,
        config=_CFG,
        conv_id=conv_id,
        user_message=msg,
        images=list(images),
        files=list(files),
        workspace=tmp,
    )
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, st, mm, conv_id




def test_delegate_guard_depth_limit():
    """嵌套深度 3 跳被拒（§12#17：全局 ≤2 跳）。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.delegate import delegate_depth_var
    from backend.orchestration.state import PipelineState

    class FakeWs:
        async def send_json(self, payload):
            pass

    class FakeCtx:
        websocket = FakeWs()
        config = _CFG

    state = PipelineState(conv_id="c1")
    token = delegate_depth_var.set(2)  
    try:
        result = asyncio.run(anchor_registry.call(
            "delegate", state, FakeCtx(), {"goal": "x", "role": "expert"}))
    finally:
        delegate_depth_var.reset(token)
    assert result["success"] is False
    assert "深度超限" in result["summary"]


def test_delegate_guard_bad_role_and_goal():
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState

    class FakeWs:
        async def send_json(self, payload):
            pass

    class FakeCtx:
        websocket = FakeWs()
        config = _CFG

    state = PipelineState(conv_id="c1")
    r1 = asyncio.run(anchor_registry.call("delegate", state, FakeCtx(), {"goal": "x", "role": "planner"}))
    assert r1["success"] is False and "未知委派角色" in r1["summary"]
    r2 = asyncio.run(anchor_registry.call("delegate", state, FakeCtx(), {"goal": "  ", "role": "expert"}))
    assert r2["success"] is False and "goal 不能为空" in r2["summary"]




def test_parse_expert_output():
    from backend.orchestration.delegate import parse_expert_output

    r = parse_expert_output(EXPERT_JSON)
    assert r["requirement_confirm"].startswith("确认需求")
    assert len(r["plan_list"]) == 3
    assert r["plan_list"][0]["step"] == "拆解需求"
    assert r["assumptions"] == ["使用 FastAPI"]
    r2 = parse_expert_output('```json\n{"plan_list":[{"step":"a"}]}\n```')
    assert len(r2["plan_list"]) == 1
    assert parse_expert_output("啥都没有")["plan_list"] == []


def test_summary_600():
    from backend.orchestration.delegate import _summary_600

    assert len(_summary_600("短")) == 1
    long = "x" * 1200
    s = _summary_600(long)
    assert len(s) <= 600 and s.endswith("…")


def test_expert_tools_no_delegate():
    """§12#22：专家 toolset=full 不含 delegate（工具层不暴露委派工具）。"""
    from backend.tools.subtask_tool import _all_tools_schemas
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas()}
    assert "delegate" not in names
    assert "subtask" not in names
    assert "file_read" in names




def test_plan_mode_end_to_end():
    """18 号细则 1：plan 判定 → 自主循环（委派专家 → 计划 JSON 提取 → 文本收尾），无确认 gate。"""
    tmp = tempfile.mkdtemp(prefix="dc_i2_plan_")
    state, sent, st, mm, conv_id = _run_turn(tmp, "帮我实现登录接口", FakeLLM(), images=("a", "b"))
    
    assert state.need_split is True
    assert state.mode == "solo"
    assert state.gate is None and state.turn_done is True
    assert len(state.plan_list) == 3  
    types = [e["type"] for e in sent]
    
    
    emitted = [e for e in sent if e["type"] == "plan_emitted"]
    assert emitted and len(emitted[-1].get("plan_list", [])) == 3
    assert "done" in types

    
    state2, sent2, st2, mm2, conv_id2 = _run_turn(tmp, "确认", FakeLLM(), conv_id=conv_id)
    assert state2.gate is None and state2.turn_done is True
    assert len(state2.plan_list) == 3
    assert "done" in [e["type"] for e in sent2]


def test_plan_isolation_checkpoint():
    """§5.2 隔离检查点：大哥上下文无专家讨论细节——回填仅摘要 ≤600，plan_list 结构化。"""
    tmp = tempfile.mkdtemp(prefix="dc_i2_isol_")
    state, sent, st, mm, conv_id = _run_turn(tmp, "帮我写个工具", FakeLLM(), images=("a", "b"))
    
    msgs = mm.get_messages(conv_id)
    joined = "\n".join(m.get("content") or "" for m in msgs)
    assert "assumptions" not in joined or "使用 FastAPI" not in joined
    
    assert all(isinstance(p, dict) and p.get("step") for p in state.plan_list)


def test_confirm_execute_chain():
    """18 号细则 1：确认链退役——意图/实施确认 gate 删除，自主循环连续多轮直接完成。"""
    tmp = tempfile.mkdtemp(prefix="dc_i2_exec_")
    state, sent, st, mm, conv_id = _run_turn(tmp, "帮我实现登录接口", FakeLLM(), images=("a", "b"))
    assert state.gate is None and state.turn_done is True

    
    state2, sent2, st2, mm2, conv_id2 = _run_turn(tmp, "确认", FakeLLM(), conv_id=conv_id)
    assert state2.gate is None and state2.turn_done is True
    assert len(state2.plan_list) == 3

    
    state3, sent3, st3, mm3, conv_id3 = _run_turn(tmp, "确认", FakeLLM(final_text="已完成执行，登录接口可用"), conv_id=conv_id)
    assert state3.gate is None and state3.turn_done is True
    state4, sent4, st4, mm4, conv_id4 = _run_turn(tmp, "确认", FakeLLM(final_text="已完成执行，登录接口可用"), conv_id=conv_id)
    assert state4.gate is None
    assert state4.turn_done is True
    assert state4.mode == "solo"
    types4 = [e["type"] for e in sent4]
    assert "done" in types4


def test_confirm_revise_replan():
    """18 号细则 1：计划确认 gate 退役——用户修改意见作为普通消息进自主循环（模型自主吸收重出计划）。"""
    tmp = tempfile.mkdtemp(prefix="dc_i2_revise_")
    state, sent, st, mm, conv_id = _run_turn(tmp, "帮我实现登录接口", FakeLLM(), images=("a", "b"))
    assert state.gate is None and state.turn_done is True

    
    state2, sent2, st2, mm2, conv_id2 = _run_turn(tmp, "第二步改成用 JWT", FakeLLM(), conv_id=conv_id)
    assert state2.gate is None and state2.turn_done is True
    assert len(state2.plan_list) == 3




def test_requirement_confirm_tools_readonly():
    """v3.26：需求确认阶段只暴露只读工具（机制禁写——write/command/delegate 不注入）。"""
    from backend.tools import tool_registry
    from backend.tools.base import strip_tool_prefix

    names = {strip_tool_prefix(s["function"]["name"]) for s in tool_registry.list_openai_schemas(only_readonly=True)}
    
    assert "apply_patch" not in names and "cleanup_temp" not in names
    assert "command" not in names
    assert "delegate" not in names and "subtask" not in names
    assert "request_confirm" not in names and "request_review" not in names
    
    assert "file_read" in names and "grep" in names and "glob" in names and "web_fetch" in names




def test_request_confirm_anchor_sets_gate():
    """v3.85：request_confirm 锚点保持未实现（v3.41 确认聊天化，弹框机制 v3.77 移除）——
    调用返回未实现，不设 gate。"""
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

    state = PipelineState(conv_id="c1", mode="plan", plan_list=[{"id": 1, "step": "a"}])
    result = asyncio.run(anchor_registry.call("request_confirm", state, FakeCtx(), {"message": "确认计划？"}))
    assert result["success"] is False
    assert "尚未实现" in result["summary"]
    assert state.gate is None




def test_delegate_duplicate_goal_rejected():
    from backend.orchestration.delegate import run_delegate
    from backend.orchestration.state import PipelineState

    class FakeCtx:
        workspace = ""

    state = PipelineState(conv_id="c1")
    
    
    state.anchor_stats = {"last_delegate_goal": "同一目标"}
    result = asyncio.run(run_delegate(state, FakeCtx(), {"goal": "同一目标", "role": "expert"}))
    assert result["success"] is False
    assert "已拒绝" in result["summary"]




def test_understand_intent_tag_in_reasoning_consumed():
    """标签进思考设计：模型在 reasoning 中标注【意图】标签 →
    ① 正文（text）不含标签（干净，流式展示无闪现）；
    ② A 通道声明从 reasoning 解析消费（画像/flow_key 同步）；
    ③ understand 确认点发 done 定稿（无 assistant_message 确认消息）。
    """
    class TagLLM:
        """understand 阶段 reasoning 带【意图】标签，正文干净。"""

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            
            yield ("reasoning_start", "")
            yield ("reasoning", "分析需求。\n【意图】交付=answer；复杂度=easy；风险=low；规模=small")
            yield ("reasoning_end", "")
            yield ("text", "我理解需求：实现登录接口。")
            yield ("usage", usage)

    tmp = tempfile.mkdtemp(prefix="dc_i2_tag_")
    state, sent, st, mm, conv_id = _run_turn(tmp, "实现登录接口", TagLLM())
    
    assert state.gate is None and state.turn_done is True
    
    assert getattr(state, "flow_key", "") == "", \
        f"形态画像退役后 flow_key 不应再写入: flow_key={getattr(state, 'flow_key', '')}"
    
    types = [e["type"] for e in sent]
    assert "done" in types
    assert "assistant_message" not in types
