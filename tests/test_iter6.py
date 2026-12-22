"""Deep Collab 迭代 6（探索模式，M4）测试。

14 号收敛（阶段 3）：探索模式档位收编——不再由 len(plan_list) 判 explore，
流程形状以意图画像复杂度为准（flow_key 四维）；探索链与 plan 统一（需求确认 →
出计划 → 计划确认 gate → 确认后流程表分段执行，stage_checkpoint 承担阶段化）。
本节保留：判② 档位收编断言、专家 stage_list 解析（parse_expert_output 兼容保留）、
统一 plan 链、request_stage_confirm 锚点护栏（兼容保留）。
- 单测纯机械 / fake LLM，0 真实 API 调用
"""

import asyncio
import json
import os
import re
import sys
import tempfile
import time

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


EXPERT_JSON_13STEPS = json.dumps({
    "requirement_confirm": "确认需求：完成一个大型多阶段系统。",
    "plan_list": [{"id": i, "step": f"步骤{i}", "verifiable": f"验收{i}"} for i in range(1, 14)],
    "stage_list": [
        {"id": 1, "name": "基础框架", "goal": "搭建基础框架", "plan_ids": [1, 2, 3, 4]},
        {"id": 2, "name": "核心功能", "goal": "实现核心功能", "plan_ids": [5, 6, 7, 8, 9]},
        {"id": 3, "name": "集成验收", "goal": "集成与验收", "plan_ids": [10, 11, 12, 13]},
    ],
    "assumptions": ["使用 FastAPI"],
})


EXPERT_REVISED_JSON = json.dumps({
    "requirement_confirm": "确认需求：完成一个大型多阶段系统（修订版）。",
    "plan_list": [{"id": i, "step": f"步骤{i}", "verifiable": f"验收{i}"} for i in range(1, 14)],
    "stage_list": [
        {"id": 1, "name": "框架", "goal": "搭建框架", "plan_ids": [1, 2]},
        {"id": 2, "name": "数据层", "goal": "实现数据层", "plan_ids": [3, 4, 5]},
        {"id": 3, "name": "业务逻辑", "goal": "实现业务逻辑", "plan_ids": [6, 7, 8, 9]},
        {"id": 4, "name": "集成", "goal": "集成与验收", "plan_ids": [10, 11, 12, 13]},
    ],
    "assumptions": ["使用 FastAPI"],
})

TEST_LIST_JSON = '{"test_list": ["echo ok", {"name": "检查", "command": "echo ok2"}]}'
VERDICT_PASS = '{"verdict": "pass", "issues": [], "suggestions": []}'
VERDICT_FAIL = '{"verdict": "fail", "issues": ["阶段2粒度过重"], "suggestions": ["拆分阶段2"]}'
REVIEW_PASS = '{"verdict": "pass", "issues": [], "suggestions": []}'


class FakeWs:
    """最小 ws 桩：send_json 收集事件；receive_json 挂起（避免 stop listener
    因 AttributeError 置位 cancel_event 打断工具循环——role_runner 的
    start_stop_listener 对异常连接会 set cancel_event，导致 turn 提前收尾）。"""

    def __init__(self):
        self.sent = []
        self._pending = asyncio.Event()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await self._pending.wait()
        raise asyncio.CancelledError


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


def _run_turn(tmp, msg, llm, conv_id=None):
    """跑一轮 fsm step（沿用 test_iter5 基建），返回 (state, sent, st, mm)。"""
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    mm, st, ws = _make_env(tmp)
    if conv_id is None:
        conv_id = mm.create_conversation()["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")

    state = st.load(conv_id) or PipelineState(conv_id=conv_id, started_at=int(time.time()))
    if not state.gate:
        state.reset_for_new_turn()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id=conv_id, user_message=msg, workspace=tmp,
    )
    asyncio.run(step(state, ctx, st))
    return state, ws.sent, st, mm


class ExploreFakeLLM:
    """探索链 fake：

    - 子会话：user goal 含「请评审」→ 评审员 verdict pass；否则专家 → 13 步 + 3 阶段
      （goal 以「请为任务制定计划」开头）或修订版（goal 以「请根据评审意见」开头）；
    - 主会话出计划轮（system 含「分步计划」）→ 调 delegate(role=expert)；
    - 主会话评审轮（system 含「阶段制定评审」）→ verdict（默认 pass）；
    - 主会话修订轮（system 含「阶段制定修订」）→ 调 delegate 专家修订；
    - 主会话阶段执行轮（system 含「探索模式阶段执行」）按工具历史序列：
      n_tool==0 → 输出 test_list JSON + 调 run_mechanical_tests（验证 role_runner
                  实时落盘：模型文本输出 + 同轮调工具，test_list 立即可用）；
      n_tool==1 → 调 request_review(kind=deliverable, target=阶段X)；
      n_tool==2 → 调 request_stage_confirm（默认）/ 直接文本（skip_stage_confirm=True）；
      n_tool>=3 → 输出阶段汇报文本。
    """

    def __init__(self, expert_json=EXPERT_JSON_13STEPS, review_verdict=VERDICT_PASS,
                 skip_stage_confirm=False):
        self.expert_json = expert_json
        self.review_verdict = review_verdict
        self.skip_stage_confirm = skip_stage_confirm

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 12, "completion_tokens": 6, "total_tokens": 18}
        goal = next((m.get("content") or "") for m in messages if m.get("role") == "user")
        
        if "请评审" in goal:
            yield ("text", REVIEW_PASS)
            yield ("usage", usage)
            return
        if goal.startswith("请为任务制定计划") or goal.startswith("请根据评审意见"):
            yield ("text", self.expert_json)
            yield ("usage", usage)
            return

        sys_text = "\n".join(m.get("content") or "" for m in messages if m.get("role") == "system")
        n_tool = sum(1 for mm in messages if mm.get("role") == "tool")
        
        if "solo 模式" in sys_text:
            if n_tool == 0:
                
                
                yield ("text", EXPERT_JSON_13STEPS)
            else:
                yield ("text", "计划已产出，确认要点后结束本轮。")
            yield ("usage", usage)
            return
        
        if "流程阶段执行" in sys_text:
            if "计划制定" in sys_text:
                
                
                yield ("text", self.expert_json)
            else:
                yield ("text", "本阶段完成。")
            yield ("usage", usage)
            return
        
        if "阶段制定评审" in sys_text:
            yield ("text", self.review_verdict)
            yield ("usage", usage)
            return
        
        if "评估任务规模" in sys_text:
            if n_tool == 0:
                yield ("text", "")
                yield ("tool_calls", [{
                    "id": "tc-dg",
                    "function": {"name": "delegate",
                                 "arguments": json.dumps({"goal": "请为任务制定计划：大型多阶段系统", "role": "expert"})},
                }])
            else:
                yield ("text", "专家已产出计划，确认要点后结束本轮。")
            yield ("usage", usage)
            return
        
        if "阶段制定修订" in sys_text:
            if n_tool == 0:
                yield ("text", "")
                yield ("tool_calls", [{
                    "id": "tc-dg2",
                    "function": {"name": "delegate",
                                 "arguments": json.dumps({"goal": "请根据评审意见修订阶段制定：重划阶段", "role": "expert"})},
                }])
            else:
                yield ("text", "专家已完成阶段制定修订，结束本轮。")
            yield ("usage", usage)
            return
        
        if "探索模式阶段执行" in sys_text:
            m = re.search(r"阶段 (\d+)/", sys_text)
            stage_no = m.group(1) if m else "1"
            if n_tool == 0:
                yield ("text", TEST_LIST_JSON)
                yield ("tool_calls", [{
                    "id": "tc-mt",
                    "function": {"name": "run_mechanical_tests", "arguments": "{}"},
                }])
            elif n_tool == 1:
                yield ("text", "")
                yield ("tool_calls", [{
                    "id": "tc-rv",
                    "function": {"name": "request_review",
                                 "arguments": json.dumps({"kind": "deliverable", "target": f"阶段{stage_no}"})},
                }])
            elif n_tool == 2:
                
                
                yield ("text", f"阶段{stage_no}完成汇报（自主循环收尾）。")
            else:
                yield ("text", f"阶段{stage_no}完成，汇报结束。")
            yield ("usage", usage)
            return
        yield ("text", "（兜底回复）")
        yield ("usage", usage)




def test_parse_expert_output_plan_list_only():
    from backend.orchestration.delegate import parse_expert_output
    r = parse_expert_output(EXPERT_JSON_13STEPS)
    assert len(r["plan_list"]) == 13
    
    assert "stage_list" not in r




def test_explore_plan_chain_unified_with_plan():
    """18 号细则 1 + v3.85 固定 solo：探索旧链退役——大任务在 solo 自主循环中
    由主模型输出计划 JSON → 提取 plan_list（待办展示）→ 首轮完成。"""
    tmp = tempfile.mkdtemp(prefix="dc_i6_plan_")
    llm = ExploreFakeLLM()
    state, sent, st, mm = _run_turn(tmp, "做一个大型多阶段系统", llm)

    assert state.mode == "solo"                     
    assert state.gate is None and state.turn_done is True  

    types = [e.get("type") for e in sent]
    assert "done" in types
    
    plan_msgs = [e for e in sent if e.get("type") == "assistant_message" and e.get("speaker") == "expert"]
    assert plan_msgs, "专家计划应作为正文消息推送"
    assert "专家计划" in plan_msgs[0].get("content", "")
    assert len(state.plan_list) == 13                  

















