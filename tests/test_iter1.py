"""Deep Collab 迭代 1（M1 骨架）测试 —— 编排层：模式记录 + 锚点通道。

验收点（对应迭代计划 I1）：
- 判② 判定 0 LLM 调用（纯 Python len()）；入口守卫命中 → 强制分步且不落 solo
- state 字段按 §9.1 落盘（序列化 round-trip）
- 锚点通道注册表：四通道骨架就位、未实现通道 0-token 拒绝、不暴露给模型
- solo 端到端：大哥工具循环 → done；plan 路径：判② → gate=wait_confirm
- role_runner 无声明机制残留（§12#15 验证）
"""

import asyncio
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "upgrade_to_collab_ctx_chars": 20000,
        "max_tool_iters": 25,
    },
}




def test_entry_guard_pass():
    from backend.orchestration.handlers.analyze import entry_guard

    ok, reason = entry_guard("正常消息", [], [], _CFG)
    assert ok is False and reason == ""


def test_entry_guard_force_split():
    from backend.orchestration.handlers.analyze import entry_guard

    assert entry_guard("x" * 20001, [], [], _CFG)[0] is True          
    assert entry_guard("hi", ["a", "b"], [], _CFG)[0] is True         
    assert entry_guard("hi", [], ["f1", "f2"], _CFG)[0] is True       
    
    
    ok, reason = entry_guard("hi", ["a"], [], _CFG)
    assert ok is True and "不支持多模态" in reason


def test_entry_guard_image_role_multimodal_not_forced():
    """角色开启多模态时 1 图不强制分步（图可见，无需求缺失风险）。"""
    from backend.orchestration.handlers.analyze import entry_guard

    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "k", "base_url": "http://x",
        "models": [{"name": "glm-5.2"}],
    }]
    ok, reason = entry_guard("hi", ["a"], [], cfg)
    assert ok is False and reason == ""


def test_entry_guard_role_multimodal_switch():
    """v3.87：角色级多模态开关是唯一依据——关=强制分步（走识图），开=直接看图。"""
    from backend.orchestration.handlers.analyze import entry_guard

    cfg = dict(_CFG)
    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": False}}
    cfg["providers"] = [{
        "id": "glm", "api_key": "k", "base_url": "http://x",
        "models": [{"name": "glm-5.2"}],
    }]
    ok, reason = entry_guard("hi", ["a"], [], cfg)
    assert ok is True and "不支持多模态" in reason

    cfg["roles"] = {"main": {"provider_id": "glm", "model": "glm-5.2", "multimodal": True}}
    ok, reason = entry_guard("hi", ["a"], [], cfg)
    assert ok is False and reason == ""

    ok, reason = entry_guard("hi", ["a"], [], cfg, role="expert")
    assert ok is True and "不支持多模态" in reason




def test_extract_plan_list_forms():
    from backend.orchestration.handlers.analyze import extract_plan_list

    j = extract_plan_list('{"plan_list":[{"id":1,"step":"s1","verifiable":"v1"},{"id":2,"step":"s2"}]}')
    assert len(j) == 2 and j[0]["step"] == "s1" and j[1]["verifiable"] == ""
    cb = extract_plan_list('```json\n{"plan_list":[{"step":"a"}]}\n```')
    assert len(cb) == 1 and cb[0]["step"] == "a"
    assert extract_plan_list("没有计划") == []


def test_extract_plan_list_in_noisy_reasoning():
    """v3.60：思考内容（reasoning）兜底提取——长文本中混有其它 JSON 也能精确截取。

    回归点：贪婪正则 `\{[\s\S]*"plan_list"[\s\S]*\}` 会把同文本里其它 JSON 一并
    包进候选导致 json.loads 失败；改为括号配对（含 []）截取最小 plan_list 段。
    """
    from backend.orchestration.handlers.analyze import extract_plan_list

    
    noisy = (
        '思考：先查工具定义 {"name": "read_file", "args": {"path": "x.py"}}，'
        '然后规划：{"plan_list": [{"step": "分析", "verifiable": "文档"}, {"step": "实现"}]} '
        '最后写代码 {"name": "apply_patch", "patch": "*** Update File: x.py"}'
    )
    got = extract_plan_list(noisy)
    assert len(got) == 2, f"应从嘈杂思考文本中提取 2 步，实际: {got}"
    assert got[0]["step"] == "分析" and got[1]["step"] == "实现"

    
    assert extract_plan_list("好的，我先分析需求，然后设计方案，最后实现。") == []




def test_state_roundtrip():
    """§9.1 字段经真实 SQLite 表 round-trip 无损。"""
    import sqlite3

    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import _CREATE_TABLE_SQL, _INSERT_SQL

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_TABLE_SQL)

    st = PipelineState(
        conv_id="c1",
        mode="plan",
        gate="wait_confirm",
        need_split=True,
        plan_list=[{"id": 1, "step": "a", "verifiable": "v"}],
        test_list=["test1"],
        active_role="main",
        collaborators=["main"],
        cost_total=1.5,
        cost_budget=10.0,
        abort_reason=None,
    )
    row = st.to_row()
    
    
    conn.execute(_INSERT_SQL, row + (0,))
    loaded = PipelineState.from_row(conn.execute("SELECT * FROM pipeline_state WHERE conv_id='c1'").fetchone())
    assert loaded.mode == "plan"
    assert loaded.gate == "wait_confirm"
    assert loaded.need_split is True
    assert loaded.plan_list[0]["step"] == "a"
    assert loaded.test_list == ["test1"]
    assert loaded.cost_total == 1.5
    assert loaded.cost_budget == 10.0
    
    assert loaded.cost_by_role["main"] == 0.0
    assert loaded.cost_by_role["inspector"] == 0.0


def test_state_reset_for_new_turn():
    from backend.orchestration.state import PipelineState

    st = PipelineState(conv_id="c1", mode="collab", gate="wait_confirm", need_split=True,
                       plan_list=[{"step": "x"}], cost_total=3.0, started_at=99)
    st.reset_for_new_turn()
    
    assert st.mode == "collab" and st.turn_done is False
    assert st.gate is None and st.need_split is False
    
    assert st.plan_list == [{"step": "x"}]
    assert st.cost_total == 3.0  
    assert st.started_at == 99




def test_store_crud():
    tmp = tempfile.mkdtemp(prefix="dc_i1_")
    os.environ["SUPERGUY_DATA_DIR"] = tmp
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = PipelineState(conv_id="c1", mode="solo", need_split=False)
    st.save(state)
    loaded = st.load("c1")
    assert loaded is not None and loaded.mode == "solo"
    assert st.exists("c1") is True
    loaded.mode = "plan"
    st.save(loaded)
    assert st.load("c1").mode == "plan"
    st.delete("c1")
    assert st.exists("c1") is False




def test_anchor_registry_skeletons():
    from backend.orchestration.anchors import anchor_registry
    from backend.tools.base import strip_tool_prefix

    ids = set(anchor_registry.list_ids())
    assert {"delegate", "request_review", "run_mechanical_tests", "request_confirm"} <= ids
    
    assert set(anchor_registry.implemented_ids()) == {
        "delegate", "request_review", "run_mechanical_tests", "request_stage_transition",
    }
    schemas = anchor_registry.list_openai_schemas()
    assert {strip_tool_prefix(s["function"]["name"]) for s in schemas} == {
        "delegate", "request_review", "run_mechanical_tests", "request_stage_transition"}


def test_anchor_call_unknown_rejected():
    """未知锚点通道调用被 0-token 拒绝，不执行、不产生 LLM。"""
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
    result = asyncio.run(anchor_registry.call("no_such_anchor", state, FakeCtx(), {"kind": "plan", "target": "x"}))
    assert result["success"] is False
    assert "未知锚点通道" in result["summary"]




def test_role_runner_no_declare():
    """声明机制已整体废弃（§12#15）：无 declare 参数、无拦截路径、无声明工具导入。"""
    import inspect

    from backend.orchestration import role_runner

    src = inspect.getsource(role_runner)
    assert "declare_names =" not in src
    assert "declare_hit" not in src
    assert "bad_declare_ids" not in src
    assert "declare_only" not in inspect.signature(role_runner.run_role_turn).parameters




class FakeLLMManager:
    """模拟 stream_chat_with_tools：一次产出 text + usage。"""

    def __init__(self, text: str):
        self.text = text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None,
                                     **kwargs):
        yield ("text", self.text)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    return mm, st, ws


def _run_turn(tmp, msg, llm_text, images=(), files=(), conv_id=None):
    import asyncio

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
        llm_manager=FakeLLMManager(llm_text),
        config=_CFG,
        conv_id=conv_id,
        user_message=msg,
        images=list(images),
        files=list(files),
    )
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, st, conv_id


def test_solo_end_to_end():
    tmp = tempfile.mkdtemp(prefix="dc_i1_solo_")
    state, sent, st, conv_id = _run_turn(tmp, "帮我写个 hello.py", "已完成：hello.py 已创建")
    
    assert state.mode == "solo"
    assert state.need_split is False
    assert state.gate is None and state.turn_done is True
    types = [e["type"] for e in sent]
    assert "mode_decided" in types  
    assert "done" in types  
    done = next(e for e in sent if e["type"] == "done")
    assert done["mode"] == "solo"
    assert done["cost_total"] > 0  
    
    assert st.load(conv_id).mode == "solo"


def test_entry_guard_plan_path():
    """18 号细则 1：入口守卫命中（附件超限）→ plan 判定（会话标签），自主循环无阶段 gate——
    v3.61 起模型输出计划 JSON 不再提取（计划自然输出正文，不提取/不展示/不推进）。"""
    tmp = tempfile.mkdtemp(prefix="dc_i1_plan_")
    plan_json = '{"plan_list":[{"id":1,"step":"拆解需求","verifiable":"需求清单"},{"id":2,"step":"实现","verifiable":"代码"},{"id":3,"step":"测试","verifiable":"通过"}]}'
    
    state, sent, st, conv_id = _run_turn(tmp, "帮我实现登录接口", plan_json, images=("a", "b"))
    assert state.need_split is True
    assert state.mode == "solo"
    
    assert state.gate is None and state.turn_done is True
    
    assert len(state.plan_list) == 0
    types = [e["type"] for e in sent]
    assert "plan_emitted" not in types

    
    state, sent, st, conv_id = _run_turn(tmp, "继续", "执行完成", conv_id=conv_id)
    assert state.gate is None and state.turn_done is True
    done = next(e for e in sent if e["type"] == "done")
    assert done["mode"] == "solo"


def test_entry_guard_granularity_upgrade():
    """粒度守卫（§3.4）：入口守卫 + 需求上下文超长 → plan 判定（宁升不降），自主循环无 gate。"""
    tmp = tempfile.mkdtemp(prefix="dc_i1_gran_")
    long_msg = "请帮我实现一个完整系统" + ("x" * 20001)  
    plan_json = '{"plan_list":[{"step":"a"},{"step":"b"},{"step":"c"}]}'
    state, sent, st, conv_id = _run_turn(tmp, long_msg, plan_json)
    assert state.need_split is True
    assert state.mode == "solo"
    assert state.gate is None and state.turn_done is True  
