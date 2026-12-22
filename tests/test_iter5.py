"""Deep Collab 迭代 5（协作模式端到端）测试 —— M3 后半。

验收点（对应迭代计划 I5）：
- 协作模式判②：7-12 步 → mode=collab（§3.3）
- 协作执行链：用户确认后 _run_collab_exec 跑通；test_list 文本解析写入 state.test_list + test_list_emitted 事件（§7.2 产出时机）
- 透明化兜底：协作模式未评审即交付 → done 事件 anchor_completion.unreviewed_delivery=true + 汇报标注「未评审即交付」（§4.1/§12#24）
- 补评一次：request_supplement_review 成功且不计入 review_counter；第 2 次补评被拒；未评审过时补评被拒（前提不成立）
- collaborators_changed：delegate 委派成功后发射事件（§15.5）
- 单测纯机械 / fake LLM，0 真实 API 调用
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
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


EXPERT_JSON_8STEPS = json.dumps({
    "requirement_confirm": "确认需求：完成一个多模块数据导入工具。",
    "plan_list": [{"id": i, "step": f"步骤{i}", "verifiable": f"验收{i}"} for i in range(1, 9)],
    "assumptions": ["使用 FastAPI"],
})


EXEC_TEXT_WITH_TESTLIST = (
    "我先产出验收清单：\n"
    '```json\n{"test_list": ["pytest tests/test_import.py", {"name":"类型检查","command":"pyright src/"}]}\n```\n'
    "已执行计划，机械测试由系统跑，本次未做交付物评审（跳过）。汇报完成：导入工具可用。"
)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class _Ctx:
    """最小 ctx shim：携带 anchors / delegate 复用所需的 config/workspace/websocket。"""
    def __init__(self, ws, config=None, workspace=""):
        self.websocket = ws
        self.config = config or _CFG
        self.workspace = workspace


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    return mm, st, ws


def _run_turn(tmp, msg, llm, images=(), files=(), conv_id=None, existing_state=None):
    """跑一轮 fsm step，返回 (state, sent_events, st, mm, conv_id)。"""
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm, st, ws = _make_env(tmp)
    if conv_id is None:
        conv_id = mm.create_conversation()["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")

    if existing_state is not None:
        state = existing_state
    else:
        state = st.load(conv_id) or PipelineState(conv_id=conv_id, started_at=int(__import__("time").time()))
    if not state.gate:
        state.reset_for_new_turn()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id=conv_id, user_message=msg,
        images=list(images), files=list(files), workspace=tmp,
    )
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, st, mm, conv_id


class CollabFakeLLM:
    """协作链 fake：子会话(专家)→8步计划；主会话出计划阶段→调 delegate；执行阶段→输出含 test_list 文本的汇报。"""

    def __init__(self, expert_json=EXPERT_JSON_8STEPS, exec_text=EXEC_TEXT_WITH_TESTLIST):
        self.expert_json = expert_json
        self.exec_text = exec_text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
        is_sub = any("委派任务" in (m.get("content") or "") for m in messages)
        if is_sub:
            yield ("text", self.expert_json)
            yield ("usage", usage)
            return
        has_tool_result = any(m.get("role") == "tool" for m in messages)
        
        
        if not has_tool_result and any("任务分步计划" in (m.get("content") or "") for m in messages if m.get("role") == "system"):
            yield ("text", "")
            yield ("tool_calls", [{
                "id": "tc1", "function": {"name": "delegate",
                                          "arguments": json.dumps({"goal": "请为任务制定计划", "role": "expert"})},
            }])
            yield ("usage", usage)
        else:
            
            yield ("text", self.exec_text)
            yield ("usage", usage)




def test_extract_test_list_from_text():
    from backend.orchestration.fsm import _extract_test_list_from_text

    
    tl = _extract_test_list_from_text('```json\n{"test_list": ["pytest a.py", {"name":"x","command":"pyright"}]}\n```')
    assert len(tl) == 2
    assert tl[0]["command"] == "pytest a.py"
    assert tl[1]["name"] == "x" and tl[1]["command"] == "pyright"
    
    assert _extract_test_list_from_text("无 JSON 的纯文本") == []
    
    assert _extract_test_list_from_text("") == []




def test_delegate_emits_collaborators_changed():
    """delegate 成功后发射 collaborators_changed 事件（迭代 5）。"""
    from backend.orchestration.delegate import run_delegate
    from backend.orchestration.state import PipelineState
    from backend.core.context import set_request_context, fsm_state_var, fsm_ctx_var
    from backend.orchestration.fsm import FsmContext
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_i5_collab_chg_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    llm = CollabFakeLLM()
    set_request_context(ws=ws, llm_manager=llm, memory=mm, config=_CFG,
                        parent_conv_id="main", workspace=tmp)
    state = PipelineState(conv_id="c1", mode="collab")
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
                     conv_id="c1", user_message="制定计划", workspace=tmp)

    _s, _c = fsm_state_var.set(state), fsm_ctx_var.set(ctx)
    try:
        asyncio.run(run_delegate(state, ctx, {"goal": "请为任务制定计划", "role": "expert"}))
    finally:
        fsm_state_var.reset(_s)
        fsm_ctx_var.reset(_c)

    types = [e.get("type") for e in ws.sent]
    assert "collaborators_changed" in types
    ev = next(e for e in ws.sent if e.get("type") == "collaborators_changed")
    assert "expert" in (ev.get("collaborators") or [])