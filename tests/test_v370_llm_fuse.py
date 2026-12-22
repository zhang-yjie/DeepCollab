"""v3.70：LLM 单次调用熔断收敛测试（单轮累计熔断 guards.max_tool_input_tokens 已退役）。

验收点：
- config 迁移：旧 llm 段（max_tokens 2048/8192 + penalties）→ 重置新默认
  （max_input_tokens=600000 / max_tokens=100000）；新格式缺键补默认、已改值不覆盖
- 单次输入熔断：估算超 llm.max_input_tokens → 丢最旧非 system 历史后照常调用
  （最后一条 user = 当轮输入必留）
- 输出截断重试：truncated 且为空 → system 注入「精简思考」重试**一次**，
  预算不变（= llm.max_tokens，不再 ×2/16384 硬编码）、思考档位不变（不再降档）
- 重试仍截断 → 原样返回，无第三次调用

单测纯机械 / fake LLM，0 真实 API 调用。
"""
import asyncio
import os
import sys
import tempfile
import time
from types import SimpleNamespace

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

_BASE_CFG = {
    "llm": {"max_input_tokens": 600000, "max_tokens": 100000},
    "guards": {"max_tool_iters": 25, "max_repeat_tool_calls": 3},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)




def test_llm_legacy_block_reset_to_new_defaults():
    """旧 llm 段（8192 + penalties）→ 整体重置为 v3.70 默认（640K/384K）。"""
    from backend.config import DEFAULT_CONFIG, _ensure_llm_fuse_defaults

    merged = {"llm": {"max_tokens": 8192, "frequency_penalty": 0.3, "presence_penalty": 0.2}}
    _ensure_llm_fuse_defaults(merged)
    assert merged["llm"] == DEFAULT_CONFIG["llm"], \
        "旧 llm 段应整体重置为新默认，penalties 退役"


def test_llm_new_block_missing_key_filled():
    """新格式缺键 → 只补缺，不覆盖用户已改值。"""
    from backend.config import _ensure_llm_fuse_defaults

    merged = {"llm": {"max_tokens": 100000}}
    _ensure_llm_fuse_defaults(merged)
    assert merged["llm"]["max_tokens"] == 100000, "用户已改 max_tokens 不应被覆盖"
    assert merged["llm"]["max_input_tokens"] == 600000, "缺 max_input_tokens 应补默认"


def test_llm_absent_block_filled():
    """llm 段缺失 → 填入默认。"""
    from backend.config import DEFAULT_CONFIG, _ensure_llm_fuse_defaults

    merged = {}
    _ensure_llm_fuse_defaults(merged)
    assert merged["llm"] == DEFAULT_CONFIG["llm"]




class CaptureLLM:
    """捕获每次调用的 messages + kwargs；按脚本响应（call 序号 → (text, tool_calls, truncated)）。"""

    def __init__(self, responses=None):
        self.calls = []          
        self.responses = responses or []

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls.append({"messages": [dict(m) for m in messages], "kwargs": dict(kwargs)})
        text, tool_calls, truncated = self.responses[len(self.calls) - 1] if len(self.calls) <= len(self.responses) else ("", [], False)
        if truncated:
            yield ("truncated", True)
        yield ("text", text)
        yield ("tool_calls", tool_calls)
        yield ("usage", {"prompt_tokens": 100, "completion_tokens": 10, "total_tokens": 110})


def _run_turn(tmp, cfg, llm, llm_messages, tools=None):
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.role_runner import run_role_turn
    from backend.orchestration.state import PipelineState
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    state = PipelineState(conv_id="c1", started_at=int(time.time()))
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=llm, config=cfg,
                     conv_id="c1", workspace=tmp)
    rc = SimpleNamespace(
        role="main", model="deepseek-v4-flash", reasoning_effort="high",
        api_key="sk-test", base_url="https://api.deepseek.com/v1", api_format="chat_completions",
    )
    cancel = asyncio.Event()
    result = asyncio.run(run_role_turn(
        state, ctx, rc, llm_messages, tools or [],
        external_cancel=cancel,
    ))
    return result, llm, ws


def test_input_fuse_drops_oldest_history():
    """估算超 llm.max_input_tokens → 丢最旧非 system 历史；system + 当轮 user 必留。"""
    from backend.memory.store import _estimate_tokens

    tmp = tempfile.mkdtemp(prefix="dc_v370_infuse_")
    long_hist = "字" * 800   
    assert _estimate_tokens(long_hist) > 500
    llm_messages = [
        {"role": "system", "content": "纪律"},
        {"role": "user", "content": "旧问题1 " + long_hist},
        {"role": "assistant", "content": "旧回答1 " + long_hist},
        {"role": "user", "content": "旧问题2 " + long_hist},
        {"role": "assistant", "content": "旧回答2 " + long_hist},
        {"role": "user", "content": "当轮输入"},
    ]
    cfg = dict(_BASE_CFG, llm={"max_input_tokens": 500, "max_tokens": 384000})
    llm = CaptureLLM(responses=[("收到，基于已有信息回答", [], False)])
    result, llm, _ = _run_turn(tmp, cfg, llm, llm_messages)

    sent = llm.calls[0]["messages"]
    assert result.get("text") == "收到，基于已有信息回答"
    
    assert sent[0]["role"] == "system"
    assert sent[-1]["content"] == "当轮输入"
    
    assert all("旧" not in (m.get("content") or "") for m in sent), "旧历史应被单次输入熔断丢弃"
    assert len(sent) == 2, f"应只剩 system+当轮 user，实际 {len(sent)} 条"


def test_input_fuse_not_triggered_when_within_limit():
    """估算未超限 → 消息原样发送（不丢）。"""
    tmp = tempfile.mkdtemp(prefix="dc_v370_infuse2_")
    llm_messages = [
        {"role": "system", "content": "纪律"},
        {"role": "user", "content": "问题"},
        {"role": "assistant", "content": "回答"},
        {"role": "user", "content": "当轮输入"},
    ]
    cfg = dict(_BASE_CFG, llm={"max_input_tokens": 100000, "max_tokens": 384000})
    llm = CaptureLLM(responses=[("正常回答", [], False)])
    _run_turn(tmp, cfg, llm, llm_messages)

    sent = llm.calls[0]["messages"]
    assert len(sent) == 4, "未超限不应丢任何消息"




def test_output_truncated_retry_injects_concise_hint():
    """truncated 且空 → 重试一次：注入「精简思考」system、max_tokens 不变、档位不变。"""
    tmp = tempfile.mkdtemp(prefix="dc_v370_retry_")
    llm_messages = [{"role": "system", "content": "纪律"}, {"role": "user", "content": "写个算法"}]
    cfg = dict(_BASE_CFG, llm={"max_input_tokens": 640000, "max_tokens": 32000})
    llm = CaptureLLM(responses=[
        ("", [], True),                       
        ("重试成功：二分查找。", [], False),   
    ])
    result, llm, _ = _run_turn(tmp, cfg, llm, llm_messages)

    assert result.get("text") == "重试成功：二分查找。"
    assert len(llm.calls) == 2, "应恰好重试一次"

    retry = llm.calls[1]
    
    assert any("精简思考" in (m.get("content") or "") for m in retry["messages"]), \
        "重试请求应注入「精简思考」引导"
    assert "精简思考" not in " ".join((m.get("content") or "") for m in llm.calls[0]["messages"]), \
        "首次请求不应有精简思考引导"
    
    assert retry["kwargs"].get("max_tokens") == 32000, f"重试预算应保持输出熔断值，实际 {retry['kwargs'].get('max_tokens')}"
    
    assert retry["kwargs"].get("reasoning_effort") == "high", "重试不应降思考档"


def test_output_truncated_retry_only_once():
    """重试仍截断 → 原样返回空，无第三次调用。"""
    tmp = tempfile.mkdtemp(prefix="dc_v370_retry2_")
    llm_messages = [{"role": "user", "content": "难题"}]
    cfg = dict(_BASE_CFG)
    llm = CaptureLLM(responses=[("", [], True), ("", [], True)])
    result, llm, _ = _run_turn(tmp, cfg, llm, llm_messages)

    assert len(llm.calls) == 2, "重试仍失败时不应有第三次调用"
    assert (result.get("text") or "") == "", "重试失败应原样返回空输出"




def test_config_save_llm_whitelist(monkeypatch):
    """PUT /api/config llm 段：只收 max_input_tokens/max_tokens；旧 penalties 被丢弃。"""
    from fastapi.testclient import TestClient
    from conftest import api_headers

    tmp = tempfile.mkdtemp(prefix="dc_v370_save_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    import backend.main as main_mod
    c = TestClient(main_mod.app, headers=api_headers())

    r = c.put("/api/config", json={
        "llm": {"max_input_tokens": 100000, "max_tokens": 20000,
                "frequency_penalty": 0.5, "presence_penalty": 0.9},
    })
    assert r.json().get("ok"), r.text
    llm = c.get("/api/config").json()["llm"]
    assert llm["max_input_tokens"] == 100000
    assert llm["max_tokens"] == 20000
    assert "frequency_penalty" not in llm and "presence_penalty" not in llm, \
        "旧 penalties 键不应被保存（退役）"

    
    r2 = c.put("/api/config", json={"llm": {"max_input_tokens": 0, "max_tokens": -5}})
    assert r2.json().get("ok"), r2.text
    llm2 = c.get("/api/config").json()["llm"]
    assert llm2["max_input_tokens"] == 100000 and llm2["max_tokens"] == 20000
