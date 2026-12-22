"""test_iter19_econ_budget.py — 预算（用户手动 cost_budget 元轨）测试。

2026-08-10 档位预算移除后收窄为「手动元轨」范围：
- check_budget_status 四态（none/notice/warn/exceed，阈值可配）——仅元轨
- 单轮口径（v3.23）：用量 = 本轮增量，不跨轮累计
- state 预算字段持久化 round-trip（cost_budget/cost_budget_source/budget_overridden/budget_notice_sent）
- metrics 计数（warn/exceed）

已移除（档位预算 + 降档链 + 成本分桶，随 08 号设计功能下线）：
resolve_budget_tier / ensure_budget_tier / token 双轨 / 超限三选项 gate /
_exnext_degrade_level 降档 / record_task_cost 分桶 / count_budget_override|degrade。
v3.67：advice 兜底机制（fsm fallback 补发）随僵尸配置一并删除，用例移除。

单测纯机械 / fake LLM，0 真实 API 调用。
"""

import asyncio
import os
import sys
import tempfile
import time

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "budget": {
        "enabled": True,
        "notice_ratio": 0.60,
        "warn_ratio": 0.75,
    },
    "guards": {
        "force_split_msg_chars": 20000,
        "force_split_max_attachments": 1,
        "force_split_max_files": 1,
        "max_tool_iters": 25,
        "max_delegate_iters": 10,
        "max_test_loop": 3,
        "review_max_count": 1,
        "max_tool_input_tokens": 500000,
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


class FakeLLM:
    """最小流式 LLM：返回空内容（测试不依赖模型输出）。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat(self, messages=None, user_message="", model="", api_key="", base_url="", max_tokens=None, **kw):
        self.calls += 1
        yield ("content", "OK")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5})


def _make_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = FakeWs()
    return mm, st, ws


def _new_state(conv_id="c1", mode=None, **kw):
    from backend.orchestration.state import PipelineState

    s = PipelineState(conv_id=conv_id, started_at=int(time.time()))
    if mode is not None:
        
        s.mode = mode
    for k, v in kw.items():
        setattr(s, k, v)
    return s


def _step_once(mm, st, ws, llm, s, msg):
    from backend.orchestration.fsm import FsmContext, step

    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=llm,
        config=_CFG,
        conv_id="c1",
        user_message=msg,
        workspace=os.path.join(tempfile.gettempdir(), "dc_iter19"),
    )
    asyncio.run(step(s, ctx, st))




def test_check_budget_status_four_states():
    from backend.orchestration.budget import check_budget_status

    
    s = _new_state(cost_budget=1.00)
    s.cost_total = 0.1
    assert check_budget_status(s, _CFG) == "none"
    s.cost_total = 0.65
    assert check_budget_status(s, _CFG) == "notice"
    s.cost_total = 0.80
    assert check_budget_status(s, _CFG) == "warn"
    s.cost_total = 1.00
    assert check_budget_status(s, _CFG) == "exceed"
    
    assert check_budget_status(_new_state(), _CFG) == "none"
    
    s3 = _new_state(cost_budget=1.00)
    s3.cost_total = 0.5
    assert check_budget_status(s3, {"budget": {"notice_ratio": 0.4, "warn_ratio": 0.6}}) == "notice"
    s3.cost_total = 0.7
    assert check_budget_status(s3, {"budget": {"notice_ratio": 0.4, "warn_ratio": 0.6}}) == "warn"


def test_budget_is_per_turn_not_session():
    """v3.23：预算 = 单轮口径——会话累计已超线但本轮未超 → 不触发；本轮内超线才触发。"""
    from backend.orchestration.budget import check_budget_status, is_budget_exceeded, turn_cost_total

    
    s = _new_state(cost_budget=1.0, cost_total=2.0)
    s._turn_base_cost = 1.6
    assert turn_cost_total(s) == pytest.approx(0.4)
    assert check_budget_status(s, _CFG) == "none"
    assert is_budget_exceeded(s) is False
    
    s._turn_base_cost = 0.5
    assert check_budget_status(s, _CFG) == "exceed"
    assert is_budget_exceeded(s) is True




def test_state_budget_fields_roundtrip():
    tmp = tempfile.mkdtemp()
    mm, st, ws = _make_env(tmp)
    s = _new_state(mode="collab")
    s.cost_budget = 1.5
    s.cost_budget_source = "user"
    s.budget_overridden = True
    s.budget_notice_sent = True
    st.save(s)
    loaded = st.load("c1")
    assert loaded is not None
    assert loaded.cost_budget == 1.5
    assert loaded.cost_budget_source == "user"
    assert loaded.budget_overridden is True
    assert loaded.budget_notice_sent is True




def test_budget_metrics_counters():
    from backend import metrics

    metrics.reset_for_test()
    metrics.count_budget_warn()
    metrics.count_budget_exceed()
    text = metrics.render_metrics()
    assert "dc_budget_warns_total 1" in text
    assert "dc_budget_exceeds_total 1" in text
    
    assert "dc_budget_overrides_total" not in text
    assert "dc_budget_degrades_total" not in text
    assert "dc_advice_llm_total" not in text
    assert "dc_advice_fallback_total" not in text
    metrics.reset_for_test()
