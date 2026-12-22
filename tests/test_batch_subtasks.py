# -*- coding: utf-8 -*-
"""v3.36（2026-08-10）：batch_subtasks 批量并行委派（委派场景对照 §3 并行任务执行）。

- 可见性：main 工具列表含 batch_subtasks（不含 subtask）；子会话工具集剔除（main 专用）
- 校验：空 goals / 超上限（guards.subtask_batch_max）/ role 白名单（worker/inspector，
  subtask 只能被 worker 子会话内委派、expert 不支持批量）/ goal 空 / 子会话内拒绝
- 执行：并行拉起多个子会话（独立 task_id），结果逐项聚合（ok/failed + ref）
"""
import asyncio
import json
import sys
import tempfile
import time

from conftest import _CFG

sys.path.insert(0, ".")

from types import SimpleNamespace


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:
    """子会话 LLM：返回纯文本结果（无工具调用），记录调用次数与并发。"""

    def __init__(self, delay: float = 0):
        self.calls = 0
        self.delay = delay
        self.active_max = 0
        self._active = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        self._active += 1
        self.active_max = max(self.active_max, self._active)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            yield ("text", "已完成：任务结果摘要。")
            yield ("usage", usage)
        finally:
            self._active -= 1


def _env(cfg=None, llm=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_batch_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm or FakeLLM(), memory=mm,
        config=cfg or json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws




def test_batch_visible_to_main_only():
    from backend.orchestration.fsm import _tools_for_ctx
    from backend.tools.subtask_tool import _all_tools_schemas

    main_names = {s["function"]["name"] for s in _tools_for_ctx(SimpleNamespace(config={}), role="main")}
    assert "batch_subtasks" not in main_names, "v3.62：batch_subtasks 随自由委派通道退役，main 不可见"
    assert "subtask" not in main_names, "main 仍不可见 subtask（临时工只能被 worker 调）"
    for include in (True, False):
        sub_names = {s["function"]["name"] for s in _all_tools_schemas(include_delegate=include)}
        assert "batch_subtasks" not in sub_names, "子会话工具集不应含 batch_subtasks"




def test_batch_validation():
    from backend.tools.subtask_tool import BatchSubtasksTool

    tool = BatchSubtasksTool()

    async def run(goals, cfg=None):
        return await tool.execute(goals=goals, __config__=cfg or {})

    
    r = asyncio.run(run([]))
    assert not r.success and "非空数组" in r.message
    
    r = asyncio.run(run([{"goal": "  "}]))
    assert not r.success and "不能为空" in r.message
    
    r = asyncio.run(run([{"goal": "x", "role": "subtask"}]))
    assert not r.success and "subtask" in r.message and "worker" in r.message
    
    r = asyncio.run(run([{"goal": "x", "role": "expert"}]))
    assert not r.success and "expert" in r.message
    
    r = asyncio.run(run([{"goal": "x", "role": "boss"}]))
    assert not r.success
    
    cfg = json.loads(json.dumps(_CFG))
    cfg["guards"]["subtask_batch_max"] = 2
    r = asyncio.run(run([{"goal": "a"}, {"goal": "b"}, {"goal": "c"}], cfg))
    assert not r.success and "上限" in r.message


def test_batch_rejected_inside_subtask_session():
    """子会话内（subtask_role_var 非空）拒绝——工具集已剔除，guard 双保险。"""
    from backend.orchestration.delegate import subtask_role_var
    from backend.tools.subtask_tool import BatchSubtasksTool

    tool = BatchSubtasksTool()

    async def run():
        tok = subtask_role_var.set("worker")
        try:
            return await tool.execute(goals=[{"goal": "x"}])
        finally:
            subtask_role_var.reset(tok)

    r = asyncio.run(run())
    assert not r.success and "仅主链路" in r.message




def test_batch_parallel_execution_aggregates():
    """并行拉起 2 个子会话：独立 task_id、聚合 ok=2、事件按 task_id 区分。"""
    from backend.tools.subtask_tool import BatchSubtasksTool

    llm = FakeLLM(delay=0.2)
    ws = _env(llm=llm)
    tool = BatchSubtasksTool()

    r = asyncio.run(tool.execute(goals=[
        {"goal": "任务甲", "role": "worker"},
        {"goal": "任务乙", "role": "inspector"},
    ]))
    assert r.success
    data = r.data
    assert data["total"] == 2 and data["ok"] == 2 and data["failed"] == 0
    assert llm.calls == 2, "两个子会话各一次 LLM 调用"
    assert llm.active_max == 2, f"两个子会话应并行（最大并发 {llm.active_max}）"
    ids = {x["task_id"] for x in data["results"]}
    assert len(ids) == 2, "两个子任务应有独立 task_id"
    assert all(x["ref"] for x in data["results"]), "每项应带 ref（read_subtask_result 可读）"
    
    starts = [e for e in ws.sent if e.get("type") == "subtask_start"]
    dones = [e for e in ws.sent if e.get("type") == "subtask_done"]
    assert len(starts) == 2 and len(dones) == 2, "并行子会话事件应齐全"
    assert len({e["task_id"] for e in starts}) == 2


def test_batch_partial_failure_aggregates():
    """部分失败：单项失败不拖垮整体（返回 ok/failed 计数 + 失败摘要）。"""
    from backend.tools.subtask_tool import BatchSubtasksTool

    class FailLLM(FakeLLM):
        def __init__(self):
            super().__init__()
            self._n = 0

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            self._n += 1
            if self._n == 1:
                raise RuntimeError("模拟子会话失败")
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            yield ("text", "成功结果")
            yield ("usage", usage)

    _env(llm=FailLLM())
    tool = BatchSubtasksTool()

    r = asyncio.run(tool.execute(goals=[{"goal": "会失败"}, {"goal": "会成功"}]))
    assert r.success, "batch 整体成功（失败项逐项标注，不整体拒绝）"
    data = r.data
    assert data["total"] == 2 and data["ok"] == 1 and data["failed"] == 1
    failed = [x for x in data["results"] if not x["success"]]
    assert failed and "失败" in failed[0]["summary"], "失败项应带失败摘要"
