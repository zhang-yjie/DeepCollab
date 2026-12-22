# -*- coding: utf-8 -*-
"""第二批测试计划 #9：耗时/首 token/任务耗时埋点（缺口 C5/P2，C1/C4/M4）。

覆盖：
1. metrics 直方图基础设施：record_histogram 样本累积、非法值忽略、分位计算（P50/P90/P99）
2. /api/metrics 输出：Prometheus 直方图格式（bucket/sum/count）+ json snapshot 分位
3. 埋点有数据：chat_fsm 端到端一轮 → first_token_latency / first_feedback_latency /
   task_duration 直方图非空；llm_latency（trace 装饰器侧）非空
4. 任务级耗时聚合：snapshot.histograms 分位可导出（P50/P90/P99）

单测纯机械 / fake LLM，0 真实 API 调用。
"""

from conftest import api_headers
import asyncio
import json
import os
import sys
import tempfile

import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

import backend.metrics as metrics  # noqa: E402




def test_record_histogram_quantiles():
    metrics.reset_for_test()
    for v in (100, 200, 300, 400, 500, 600, 700, 800, 900, 1000):
        metrics.record_histogram("test_latency", v)
    q = metrics.histogram_quantiles("test_latency")
    assert q["count"] == 10
    assert q["sum_ms"] == 5500.0
    assert q["p50_ms"] == 500.0  
    assert q["p90_ms"] == 900.0 and q["p99_ms"] == 1000.0


def test_record_histogram_ignores_invalid():
    metrics.reset_for_test()
    metrics.record_histogram("t", None)
    metrics.record_histogram("t", -5)
    metrics.record_histogram("t", "abc")
    metrics.record_histogram("t", 1.5)
    assert metrics.histogram_quantiles("t")["count"] == 1


def test_render_metrics_histogram_format():
    metrics.reset_for_test()
    metrics.record_histogram("first_token_latency", 800)
    text = metrics.render_metrics()
    assert "# TYPE dc_first_token_latency_seconds histogram" in text
    assert 'dc_first_token_latency_seconds_bucket{le="1"} 1' in text  
    assert 'dc_first_token_latency_seconds_bucket{le="+Inf"} 1' in text
    assert "dc_first_token_latency_seconds_sum 0.8" in text
    assert "dc_first_token_latency_seconds_count 1" in text




_CFG = {
    "mode_thresholds": {"solo_max": 1, "collab_min": 7, "explore_min": 13},
    "guards": {"max_repeat_tool_calls": 3, "max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "checkpoint": {"enabled": False},
    "context": {"reset_fold_turns": 3, "reset_fold_keep_recent": 2, "compress_turns": 100},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [
        {"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}
    ],
    "scene_router": {"enabled": True, "rules": [], "default_expertise": ["encyclopedia"], "default_skill": "q-and-a",
                     "fallback_llm": {"enabled": False}},
}


class _FakeLLM:
    """solo fake：yield text + usage（触发 role_runner 首 token 埋点）。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("text", "已完成：任务已完成。")
        yield ("usage", usage)


class _Ws:
    def __init__(self, content):
        self.sent = []
        
        
        self._msgs = [
            {"type": "chat", "conversation_id": "conv-dur-1", "content": content},
            {"type": "chat", "conversation_id": "conv-dur-1", "content": "确认"},
            {"type": "chat", "conversation_id": "conv-dur-1", "content": "确认"},
            {"type": "chat", "conversation_id": "conv-dur-1", "content": "确认"},
        ]

    async def accept(self):
        pass

    async def receive_json(self):
        if self._msgs:
            return self._msgs.pop(0)
        from starlette.websockets import WebSocketDisconnect
        raise WebSocketDisconnect()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


def _drive_chat(monkeypatch):
    import backend.main as main_mod
    from backend.main import chat_fsm
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_p0_dur_")
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", _FakeLLM())
    monkeypatch.setattr(main_mod, "load_config", lambda: _CFG)

    ws = _Ws("登录接口怎么设计")
    asyncio.run(chat_fsm(ws))
    return ws, mm, st


def test_e2e_duration_metrics_recorded(monkeypatch):
    """chat_fsm 端到端一轮 → 三个耗时直方图都有数据（埋点有数据验收）。"""
    import sys
    print("STAGE: reset", file=sys.stderr)
    metrics.reset_for_test()
    print("STAGE: drive", file=sys.stderr)
    ws, mm, st = _drive_chat(monkeypatch)
    print("STAGE: driven, done events:", sum(1 for e in ws.sent if e.get("type") == "done"), file=sys.stderr)
    assert any(e.get("type") == "done" for e in ws.sent), "一轮应正常完成"

    snap = metrics.snapshot()
    print("STAGE: histograms:", list(snap["histograms"].keys()), file=sys.stderr)
    h = snap["histograms"]
    assert h["first_token_latency"]["count"] >= 1, "首 token 延迟应有样本"
    assert h["first_feedback_latency"]["count"] >= 1, "首反馈延迟应有样本"
    assert h["task_duration"]["count"] >= 1, "任务耗时应有样本"
    for name in ("first_token_latency", "first_feedback_latency", "task_duration"):
        assert h[name]["p50_ms"] >= 0 and h[name]["p90_ms"] >= h[name]["p50_ms"]
        assert h[name]["p99_ms"] >= h[name]["p90_ms"], "分位单调（P50≤P90≤P99）"




def test_traced_llm_records_latency():
    """traced_llm 装饰的调用 → llm_latency 直方图有样本（含错误调用）。"""
    from backend.trace import traced_llm

    metrics.reset_for_test()

    @traced_llm
    async def fake_call(messages, model="m", api_key="k", base_url="u"):
        return "ok"

    asyncio.run(fake_call([{"role": "user", "content": "hi"}], model="m"))
    q = metrics.histogram_quantiles("llm_latency")
    assert q and q["count"] == 1, "非流式调用应记录 llm_latency"

    @traced_llm
    async def fake_stream(messages, model="m", api_key="k", base_url="u"):
        yield ("text", "a")
        yield ("usage", {"total_tokens": 1})

    async def _consume():
        async for _ in fake_stream([{"role": "user", "content": "hi"}]):
            pass

    asyncio.run(_consume())
    q2 = metrics.histogram_quantiles("llm_latency")
    assert q2["count"] == 2, "流式调用也应记录 llm_latency"

    @traced_llm
    async def fake_err(messages, model="m", api_key="k", base_url="u"):
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        asyncio.run(fake_err([{"role": "user", "content": "hi"}]))
    q3 = metrics.histogram_quantiles("llm_latency")
    assert q3["count"] == 3, "错误调用也应计入样本"




def test_api_metrics_histograms_json(monkeypatch):
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    tmp = tempfile.mkdtemp(prefix="dc_p0_dur_api_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    from backend.memory.store import MemoryManager

    mm = MemoryManager(data_dir=tmp)
    main_mod.memory = mm
    main_mod.store = None

    metrics.reset_for_test()
    metrics.record_first_token_latency(500)
    metrics.record_first_token_latency(1500)
    metrics.record_task_duration(3000)

    client = TestClient(main_mod.app, headers=api_headers())
    
    r = client.get("/api/metrics")
    assert r.status_code == 200
    assert "dc_first_token_latency_seconds_bucket" in r.text
    assert "# TYPE dc_task_duration_seconds histogram" in r.text
    
    r2 = client.get("/api/metrics?format=json")
    data = r2.json()
    assert data["histograms"]["first_token_latency"]["count"] == 2
    assert data["histograms"]["first_token_latency"]["p50_ms"] == 500.0
    assert data["histograms"]["first_token_latency"]["p90_ms"] == 1500.0
    assert data["histograms"]["task_duration"]["p99_ms"] == 3000.0
