"""P0 回归测试：turn 完成后主循环必须退出（工业级评审 02，P0 修复）。

背景：`_finish_turn` 此前不清空 state.mode，而 main.py 的 step 循环
（`for _ in range(MAX_STEPS_PER_TURN)`，break 条件 `abort_reason or gate or not mode`，
main.py:555-558）依赖 `not state.mode` 退出。solo 完成路径实测同一用户消息
重复调用 LLM 直到 50 轮上限、重复 emit done；explore 完成路径可能重复执行
当前阶段与重复评审。

修复：`_finish_turn` 末尾置 `state.mode = None`（fsm.py），所有完成路径
（solo/plan/collab/explore 阶段收尾）统一汇到该函数，一处修复全覆盖。

本测试模拟 main.py 的循环语义（非单次 step 调用），防止同类回归。
"""

import asyncio
import os
import sys
import tempfile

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
    },
}


class CountingLLM:
    """流式调用计数 +1，直接回复文本（无工具调用）——每轮 turn 恰好 1 次 LLM 调用。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("text", "已完成：任务已完成")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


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


def _send_and_drive(mm, st, ws, llm, conv_id, msg, state, images=(), files=()):
    """模拟 main.py chat_fsm：一条用户消息落库 → step 循环（同款 break 条件）。

    v3.26 修订：main.py 在非 gate 轮会先 reset_for_new_turn（清 turn_done 等轮级
    字段，保留 mode 等会话级字段）。此前测试缺少此步 → 完成态后 turn_done 残留
    True → step 循环首次即 break，掩盖真实行为。此处补齐，贴近 main.py 语义。
    """
    from backend.orchestration.fsm import FsmContext, step

    mm.add_message(conv_id, "user", msg, msg_type="normal", source="direct", speaker="user")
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
    )
    steps = 0
    for _ in range(50):
        asyncio.run(step(state, ctx, st))
        steps += 1
        
        if state.abort_reason or state.gate or state.turn_done:
            break
    return steps


def _new_conv(mm):
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    return conv_id




def test_solo_done_exits_loop():
    from backend.orchestration.state import PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_p0_solo_")
    mm, st, ws = _make_env(tmp)
    llm = CountingLLM()
    conv_id = _new_conv(mm)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)

    steps = _send_and_drive(mm, st, ws, llm, conv_id, "帮我写个 hello.py", state)

    
    assert steps == 1, f"solo 首轮未在完成态退出，跑了 {steps} 步（P0 回归）"
    assert llm.calls == 1, f"LLM 被调用 {llm.calls} 次（应恰 1 次）"
    assert state.gate is None and state.turn_done is True
    assert state.mode == "solo"
    assert state.abort_reason is None

    
    
    
    steps2 = _send_and_drive(mm, st, ws, llm, conv_id, "确认", state)
    assert steps2 == 1, f"完成态消息轮未退出，跑了 {steps2} 步（P0 回归：单轮不空转）"
    
    assert state.gate is not None or state.turn_done is True
    assert state.mode == "solo"




def test_plan_confirm_done_exits_loop():
    from backend.orchestration.state import PipelineState

    tmp = tempfile.mkdtemp(prefix="dc_p0_plan_")
    mm, st, ws = _make_env(tmp)
    llm = CountingLLM()
    conv_id = _new_conv(mm)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)

    
    
    msg1 = "帮我实现登录接口"
    steps1 = _send_and_drive(mm, st, ws, llm, conv_id, msg1, state, files=["f1", "f2"])
    assert state.mode == "solo"
    assert state.gate is None and state.turn_done is True
    assert steps1 == 1, f"自主循环首轮未在完成态退出，跑了 {steps1} 步（P0 回归）"

    
    steps2 = _send_and_drive(mm, st, ws, llm, conv_id, "确认", state)
    assert steps2 == 1
    assert state.turn_done is True
    assert state.mode == "solo"
    assert state.gate is None




def test_explore_done_exits_loop():
    """18 号细则 1 + v3.85 固定 solo：探索旧链退役——大任务走 solo 自主循环，首轮完成即退出。

    驱动方式复用 ExploreFakeLLM（专家 13 步计划）：判档 → plan 标签 → 自主循环
    （计划 JSON 提取 → 文本收尾）→ turn_done → 主循环 1 步退出（P0 回归：不空转）。
    """
    from backend.orchestration.state import PipelineState
    from tests.test_iter6 import ExploreFakeLLM  

    tmp = tempfile.mkdtemp(prefix="dc_p0_explore_")
    mm, st, ws = _make_env(tmp)
    llm = ExploreFakeLLM()
    conv_id = _new_conv(mm)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)

    
    steps1 = _send_and_drive(mm, st, ws, llm, conv_id, "做一个大型多阶段系统", state)
    assert state.mode == "solo"
    assert state.gate is None and state.turn_done is True
    assert steps1 == 1, f"自主循环未在完成态退出，跑了 {steps1} 步"
    assert state.plan_list == [], "计划只能由 plan 工具声明，不再从收尾正文提取"
