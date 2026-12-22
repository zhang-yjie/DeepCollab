"""Deep Collab 迭代 4（评审一次制 + 机械测试）测试 —— M3 前半。

验收点（对应迭代计划 I4）：
- 同一交付物评审恰 1 次，第 2 次调用被 0-token 拒绝（§7.1/§12#16 机械计数）
- 评审输入包白名单组装：plan_text + deliverables + test_list，不含执行过程细节（§5.1）
- verdict 落盘唯一证据：plan_review_verdicts / deliver_review_verdict（§14.2）
- test_list 缺失时机械测试被拒并反向提示（§12#23）
- 机械测试全 0 LLM 调用；MAX_TEST_LOOP 超限转用户确认（§12#20）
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
        "max_test_loop": 3,
        "review_max_count": 1,
    },
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}

VERDICT_JSON = '{"verdict": "fail", "issues": ["步骤 1 缺少唯一索引", "步骤 5 JWT 未定义过期"], "suggestions": ["补充索引约束"]}'
PASS_JSON = '{"verdict": "pass", "issues": [], "suggestions": []}'


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeReviewLLM:
    """分流：评审员子会话（system 含「请评审」）→ verdict JSON；并捕获子会话 messages 供白名单断言。"""

    def __init__(self, verdict_json=VERDICT_JSON):
        self.verdict_json = verdict_json
        self.sub_messages = []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        is_sub = any("请评审" in (m.get("content") or "") for m in messages)
        if is_sub:
            self.sub_messages = list(messages)
            yield ("text", self.verdict_json)
            yield ("usage", usage)
            return
        yield ("text", "已请求评审，等待结果")
        yield ("usage", usage)


def _setup_review_env(tmp, verdict_json=VERDICT_JSON):
    """构造 request_review 调用环境：ContextVar + state + fake llm。"""
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    llm = FakeReviewLLM(verdict_json)
    set_request_context(
        ws=ws, llm_manager=llm, memory=mm, config=_CFG,
        parent_conv_id="main", workspace=tmp,
    )
    state = PipelineState(
        conv_id="c1",
        mode="collab",
        requirement_confirm={"content": "确认需求：新增登录模块"},
        plan_list=[{"id": 1, "step": "设计 users 表", "verifiable": "SQL 可执行"}],
        test_list=["pytest tests/test_auth.py"],
    )
    return state, ws, llm, mm




def test_review_once_then_rejected():
    """同一交付物评审恰 1 次；第 2 次调用被 0-token 拒绝（guard 拦截，不拉起子会话）。"""
    from backend.orchestration.anchors import anchor_registry

    tmp = tempfile.mkdtemp(prefix="dc_i4_review_once_")
    state, ws, llm, mm = _setup_review_env(tmp)

    r1 = asyncio.run(anchor_registry.call(
        "request_review", state, _Ctx(ws), {"kind": "plan", "target": "计划 v1"}))
    assert r1["success"] is True
    assert r1["verdict"] == "fail"
    assert state.review_counter.get("plan:计划 v1") == 1
    assert len(state.plan_review_verdicts) == 1
    assert state.plan_review_verdicts[0]["verdict"] == "fail"

    
    calls_before = len(llm.sub_messages)
    r2 = asyncio.run(anchor_registry.call(
        "request_review", state, _Ctx(ws), {"kind": "plan", "target": "计划 v1"}))
    assert r2["success"] is False
    assert "一次制" in r2["summary"] or "已评审过" in r2["summary"]
    assert len(llm.sub_messages) == calls_before  


def test_review_failure_retryable():
    """评审子会话失败（verdict 解析失败）→ 不计数，可重试（§7.1 语义：成功产出才计一次）。"""
    from backend.orchestration.anchors import anchor_registry

    tmp = tempfile.mkdtemp(prefix="dc_i4_review_retry_")

    class FakeBadLLM(FakeReviewLLM):
        def __init__(self):
            super().__init__("这不是 JSON 也不是 verdict")

    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    llm = FakeBadLLM()
    set_request_context(ws=ws, llm_manager=llm, memory=mm, config=_CFG,
                        parent_conv_id="main", workspace=tmp)
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="c1", plan_list=[{"id": 1, "step": "s", "verifiable": "v"}])

    r1 = asyncio.run(anchor_registry.call("request_review", state, _Ctx(ws),
                                          {"kind": "plan", "target": "计划 v1"}))
    assert r1["success"] is False
    assert state.review_counter.get("plan:计划 v1") is None  

    
    from backend.core.context import set_request_context as set2
    llm2 = FakeReviewLLM()
    set2(ws=ws, llm_manager=llm2, memory=mm, config=_CFG, parent_conv_id="main", workspace=tmp)
    r2 = asyncio.run(anchor_registry.call("request_review", state, _Ctx(ws),
                                          {"kind": "plan", "target": "计划 v1"}))
    assert r2["success"] is True
    assert state.review_counter.get("plan:计划 v1") == 1




def test_review_input_pack_whitelist():
    """评审输入包 = 需求确认书 + plan_list + test_list，不拼接历史消息（隔离检查点）。"""
    from backend.orchestration.anchors import anchor_registry

    tmp = tempfile.mkdtemp(prefix="dc_i4_inputpack_")
    state, ws, llm, mm = _setup_review_env(tmp)

    asyncio.run(anchor_registry.call("request_review", state, _Ctx(ws),
                                     {"kind": "plan", "target": "计划 v1"}))
    
    joined = "\n".join(m.get("content") or "" for m in llm.sub_messages)
    assert "确认需求：新增登录模块" in joined       
    assert "设计 users 表" in joined               
    assert "pytest tests/test_auth.py" in joined   
    
    roles = [m.get("role") for m in llm.sub_messages]
    assert roles == ["system", "user"]


def test_review_deliverable_verdict_landing():
    """交付物评审 → deliver_review_verdict 落盘 + review_verdict 事件（§14.2）。"""
    from backend.orchestration.anchors import anchor_registry

    tmp = tempfile.mkdtemp(prefix="dc_i4_deliver_")
    state, ws, llm, mm = _setup_review_env(tmp, PASS_JSON)
    state.deliverables = [{"path": "src/auth.py", "summary": "登录接口实现"}]

    r = asyncio.run(anchor_registry.call("request_review", state, _Ctx(ws),
                                         {"kind": "deliverable", "target": "交付物 auth.py"}))
    assert r["success"] is True and r["verdict"] == "pass"
    assert state.deliver_review_verdicts[0]["target"] == "交付物 auth.py"
    assert state.deliver_review_verdicts[0]["verdict"] == "pass"
    ev = next(e for e in ws.sent if e["type"] == "review_verdict")
    assert ev["verdict"] == "pass" and ev["kind"] == "deliverable"




class _Ctx:
    """锚点调用上下文（guard 读 config；execute 读 websocket/workspace）。"""

    def __init__(self, ws=None):
        self.websocket = ws
        self.config = _CFG
        self.workspace = ""


def test_tests_missing_list_rejected():
    """test_list 缺失 → 拒绝 + 反向提示大哥先 emit（§12#23）。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="c1")
    ws = FakeWs()
    r = asyncio.run(anchor_registry.call("run_mechanical_tests", state, _Ctx(ws), {}))
    assert r["success"] is False
    assert "test_list 为空" in r["summary"] and "先产出" in r["summary"]


def test_tests_run_zero_llm():
    """机械测试全 0 LLM 调用：assertion 子进程逐条执行，fake LLM 不参与。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="c1", test_list=["echo ok"])
    ws = FakeWs()

    class BoomLLM:
        def __init__(self):
            self.calls = 0

        async def stream_chat_with_tools(self, *a, **k):
            self.calls += 1
            raise AssertionError("机械测试不得调用 LLM")

    llm = BoomLLM()
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_i4_tests0_"))
    set_request_context(ws=ws, llm_manager=llm, memory=mm, config=_CFG,
                        parent_conv_id="main", workspace=tempfile.mkdtemp(prefix="dc_i4_ws_"))

    r = asyncio.run(anchor_registry.call("run_mechanical_tests", state, _Ctx(ws), {}))
    assert r["success"] is True
    assert "全部通过" in r["summary"]
    assert llm.calls == 0  
    assert state.test_loop_count == 0  
    assert state.test_results and state.test_results[0]["pass"] is True
    ev = next(e for e in ws.sent if e["type"] == "test_result")
    assert ev["name"] == "echo ok" and ev["pass"] is True


def test_tests_fail_loop_then_user_decision():
    """失败循环：计数累加；达 MAX_TEST_LOOP=3 → 返回收尾提示（v3.77 弹框机制移除，
    不再转 wait_confirm gate）。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState

    
    fail_cmd = "python -c \"import sys; sys.exit(1)\""
    state = PipelineState(conv_id="c1", test_list=[fail_cmd])
    ws = FakeWs()

    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tempfile.mkdtemp(prefix="dc_i4_loop_"))
    set_request_context(ws=ws, llm_manager=None, memory=mm, config=_CFG,
                        parent_conv_id="main", workspace=tempfile.mkdtemp(prefix="dc_i4_loopws_"))
    ctx = _Ctx(ws)

    for i in range(1, 3):
        r = asyncio.run(anchor_registry.call("run_mechanical_tests", state, ctx, {}))
        assert r["success"] is False
        assert state.test_loop_count == i
        assert state.gate is None  

    
    r3 = asyncio.run(anchor_registry.call("run_mechanical_tests", state, ctx, {}))
    assert r3["test_loop_exceeded"] is True
    assert state.test_loop_count == 3
    assert state.gate is None
    assert "已达上限" in r3["summary"] and "请结束本轮" in r3["summary"]
    assert not [e for e in ws.sent if e.get("type") == "plan_confirm_request"]


def test_tests_dangerous_command_rejected():
    """危险命令 fail-closed：run_assertion 黑名单拦截 → 该条判失败（§9.2 D5）。"""
    from backend.orchestration.assertion import run_assertion

    passed, output = asyncio.run(run_assertion("rm -rf /"))
    assert passed is False and "REJECTED" in output




def test_state_roundtrip_i4_fields():
    """test_results / test_loop_count / deliver_review_verdicts 经真实 SQLite 表往返无损。"""
    import sqlite3

    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import _CREATE_TABLE_SQL, _INSERT_SQL

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute(_CREATE_TABLE_SQL)

    st = PipelineState(
        conv_id="c1",
        test_list=["pytest tests/test_auth.py"],
        test_results=[{"name": "pytest tests/test_auth.py", "command": "pytest tests/test_auth.py", "pass": True, "output": "1 passed"}],
        test_loop_count=2,
        plan_review_verdicts=[{"target": "计划 v1", "kind": "plan", "verdict": "fail", "issues": ["x"], "suggestions": []}],
        deliver_review_verdicts=[{"target": "交付物 a", "kind": "deliverable", "verdict": "pass", "issues": [], "suggestions": []}],
        review_counter={"plan:计划 v1": 1},
    )
    row = st.to_row()
    
    conn.execute(_INSERT_SQL, row + (0,))
    loaded = PipelineState.from_row(conn.execute("SELECT * FROM pipeline_state WHERE conv_id='c1'").fetchone())
    assert loaded.test_results[0]["pass"] is True
    assert loaded.test_loop_count == 2
    assert loaded.deliver_review_verdicts[0]["verdict"] == "pass"
    assert loaded.plan_review_verdicts[0]["verdict"] == "fail"
    assert loaded.review_counter == {"plan:计划 v1": 1}


def test_tests_guard_blocks_after_exceeded():
    """超限后同轮内模型再调 run_mechanical_tests → guard 机械拒绝（§12#20 闭环）。"""
    from backend.orchestration.anchors import anchor_registry
    from backend.orchestration.state import PipelineState, Gate

    state = PipelineState(conv_id="c1", test_list=["echo ok"],
                          test_loop_count=3, gate=Gate.WAIT_CONFIRM)
    ws = FakeWs()
    r = asyncio.run(anchor_registry.call("run_mechanical_tests", state, _Ctx(ws), {}))
    assert r["success"] is False
    assert "已达上限" in r["summary"] and "请结束本轮" in r["summary"]
    assert state.test_loop_count == 3  



def test_confirm_resets_test_loop():
    """超限转用户决策后，用户确认（继续）→ test_loop_count 清零。"""
    from backend.orchestration.fsm import FsmContext, _handle_confirm_response
    from backend.orchestration.state import PipelineState, Gate
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    class FakeExecLLM:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            yield ("text", "按确认继续执行")
            yield ("usage", {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2})

    tmp = tempfile.mkdtemp(prefix="dc_i4_confirm_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    ws = FakeWs()

    state = PipelineState(conv_id=conv_id, mode="collab", gate=Gate.WAIT_CONFIRM,
                          test_loop_count=3, plan_list=[{"id": 1, "step": "s"}])
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=FakeExecLLM(), config=_CFG,
        conv_id=conv_id, user_message="确认", workspace=tmp,
    )
    state2 = asyncio.run(_handle_confirm_response(state, ctx, st))
    assert state2.gate is None
    assert state2.test_loop_count == 0  
