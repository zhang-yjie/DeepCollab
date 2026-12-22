"""M-opt B3：交互正确性（P1）测试 —— 中期验收质量优化.md §3 批次 B3。

验收点：
- _is_confirm 两层规则 + 兜底修改（fsm.py）：
  「可以再优化一下」→ 修改路径（动作词优先级 > 确认词子串）
  「不要执行这个方案」→ 修改路径（显式否定确认式句首）
  「确认，开始执行」→ 确认路径
  「好的，可以」→ 确认路径
  「不是要你改，就这样执行」→ 确认路径（动作词位置限定后不误判）
- explore 判档机械拦截：fsm.step 判出 explore → emit explore_unsupported + abort_reason，
  不静默保持等待（迭代 6 前置）

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile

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


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)




def test_is_confirm_modify_path():
    """文档指定修改路径用例。"""
    from backend.orchestration.fsm import _is_confirm

    assert _is_confirm("可以再优化一下") is False      
    assert _is_confirm("不要执行这个方案") is False    
    assert _is_confirm("先别开始") is False            
    assert _is_confirm("不确认") is False
    assert _is_confirm("这个方案有问题") is False      
    assert _is_confirm("我不确认这个计划") is False    
    assert _is_confirm("随便说点什么") is False        


def test_is_confirm_confirm_path():
    """文档指定确认路径用例。"""
    from backend.orchestration.fsm import _is_confirm

    assert _is_confirm("确认，开始执行") is True
    assert _is_confirm("好的，可以") is True
    assert _is_confirm("确认") is True
    assert _is_confirm("可以") is True
    assert _is_confirm("同意，就这样") is True
    assert _is_confirm("开始吧") is True
    assert _is_confirm("好的，开始执行") is True


def test_is_confirm_position_limited():
    """位置限定反例：全句任意匹配会误判的用例。"""
    from backend.orchestration.fsm import _is_confirm

    
    assert _is_confirm("不是要你改，就这样执行") is True
    
    assert _is_confirm("不能再等了，开始吧") is False




def test_explore_mode_no_unsupported_intercept():
    """迭代 6 实现后：explore 判档不再 emit explore_unsupported / 落 abort_reason，
    走真实阶段化链（无 plan_list → 出计划+评审；LLM 不可用时安全短路不崩）。"""
    from backend.orchestration.fsm import step, FsmContext
    from backend.orchestration.state import PipelineState
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_b3_explore_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    state = PipelineState(conv_id="c1", mode="explore")  
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=None, config=_CFG,
                     conv_id="c1", workspace=tmp)

    asyncio.run(step(state, ctx, st))

    types = [e.get("type") for e in ws.sent]
    
    assert "explore_unsupported" not in types
    assert state.abort_reason != "explore_unsupported"
    
    persisted = st.load("c1")
    assert persisted is not None and persisted.abort_reason != "explore_unsupported"
