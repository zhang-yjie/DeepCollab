# -*- coding: utf-8 -*-
"""v3.95 交卷轮加固自测：失败重试、预判收紧、预算耗尽结构化交卷、埋点分类。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.tools.subtask_tool import SubtaskTool


_STATUS_CONTRACT = (
    '输出恰好一个 JSON：{"status": "completed|partial|failed|blocked", "summary": "摘要"}'
)

_CFG = {
    "permission_mode": "ask",
    "roles": {
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek",
        "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1",
        "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300},
}


def _run(coro):
    return asyncio.run(coro)


def _turnin_args(**overrides):
    base = dict(
        conv_id="conv_r",
        task_id="task_r",
        current_msgs=[],
        llm_manager=None,
        ws=None,
        model="m",
        api_key="k",
        base_url="b",
        api_format="chat_completions",
        provider_id="p",
        reasoning_effort="none",
        full_response="非契约的普通输出文本",
        output_contract=_STATUS_CONTRACT,
        end_reason=None,
        contract_keys=("status", "summary"),
    )
    base.update(overrides)
    return base


def _exhaust_args(**overrides):
    base = dict(
        conv_id="conv_e",
        task_id="task_e",
        current_msgs=[],
        llm_manager=None,
        ws=None,
        model="m",
        api_key="k",
        base_url="b",
        api_format="chat_completions",
        provider_id="p",
        reasoning_effort="none",
        elapsed_s=1.0,
        output_contract="",
        contract_keys=(),
    )
    base.update(overrides)
    return base


def _log_text(caplog) -> str:
    return "\n".join(r.message for r in caplog.records)


def test_retry_recovers_after_truncation(caplog, monkeypatch):
    """交卷轮首次输出被截断 → 重试一次（max_tokens 翻倍、提示词说明截断）并采用第二次结果。"""
    tool = SubtaskTool()
    prompts = []
    tokens = []

    async def fake_contract_round(self, conv_id, task_id, current_msgs, llm_manager, ws,
                                  model, api_key, base_url, api_format, provider_id,
                                  reasoning_effort, prompt, max_tokens=None, json_mode=None):
        prompts.append(prompt)
        tokens.append(max_tokens)
        if len(prompts) == 1:
            return '{"status": "completed", "summary": "改动 3 文件，证据见'
        return '{"status": "completed", "summary": "补齐后的完整交卷"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args()))

    _recovered = json.loads(r)
    assert _recovered["status"] == "completed"
    assert _recovered["summary"] == "补齐后的完整交卷"
    assert _recovered["original_result"] == _turnin_args()["full_response"]
    assert tokens == [8192, 16384]
    assert "上一次交卷无效" in prompts[1]
    assert "required" not in prompts[1].lower() or "缺少的必需字段" in prompts[1]
    assert "截断" in prompts[1]
    assert "recovered on retry" in _log_text(caplog)


def test_retry_keeps_max_tokens_for_non_truncated_failure(caplog, monkeypatch):
    """非截断类失败（缺键/别名键）重试一次，但不抬高 max_tokens。"""
    tool = SubtaskTool()
    tokens = []

    async def fake_contract_round(self, *args, **kwargs):
        tokens.append(kwargs.get("max_tokens"))
        return '{"result": "completed", "message": "写成别名键"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args()))

    assert r == _turnin_args()["full_response"]
    assert tokens == [8192, 8192]
    assert "reason=missing_keys" in _log_text(caplog)


def test_retry_skipped_when_deadline_close(caplog, monkeypatch):
    """剩余硬超时时间不足 → 只问一次，不再重试（避免硬超时把整轮判为失败）。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return "not a json at all"

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(
            **_turnin_args(deadline_s=time.monotonic() + 5)))

    assert r == _turnin_args()["full_response"]
    assert calls == [1]
    assert "retry skipped" in _log_text(caplog)


def test_deadline_far_away_still_retries(monkeypatch):
    """剩余时间充裕 → 正常重试一次。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return "not a json at all"

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    _run(tool._maybe_turnin_contract(**_turnin_args(deadline_s=time.monotonic() + 600)))

    assert calls == [1, 1]


def test_no_turnin_when_original_satisfies_contract(caplog, monkeypatch):
    """原文已含全部声明必需键且 status 合法 → 不触发交卷轮并留 info 日志。"""
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return "{}"

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    raw = '{"status": "completed", "summary": "原文就是完整契约"}'
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args(full_response=raw)))

    assert r == raw
    assert calls == []
    assert "turnin contract not needed" in _log_text(caplog)


def test_turnin_triggered_when_original_missing_declared_key(monkeypatch):
    """原文只有 status、缺声明必需键（summary）→ 触发交卷轮补齐（反向偏差修复）。"""
    tool = SubtaskTool()

    async def fake_contract_round(self, *args, **kwargs):
        return '{"status": "completed", "summary": "补齐后的契约"}'

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    r = _run(tool._maybe_turnin_contract(
        **_turnin_args(full_response='{"status": "completed", "result": "缺 summary 的半成品"}')
    ))

    _recovered = json.loads(r)
    assert _recovered["status"] == "completed"
    assert _recovered["summary"] == "补齐后的契约"
    assert _recovered["original_result"] == (
        '{"status": "completed", "result": "缺 summary 的半成品"}')


def test_structured_turnin_gate(monkeypatch):
    """结构化交卷判据：契约带 findings/cases 且声明了必需键才走；任务信封族维持延期申请。"""
    from backend.tools import semantic_tasks as st

    calls = []

    async def fake_summarize(self, *args, **kwargs):
        calls.append(kwargs.get("output_contract"))
        return '{"status": "partial"}'

    monkeypatch.setattr(SubtaskTool, "_summarize_on_budget_exhausted", fake_summarize)
    tool = SubtaskTool()
    debug_contract = st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST)
    envelope = st._contract_or("task-envelope", st._CONTRACT_TASK_ENVELOPE)
    explore = st._contract_or("explore", st._CONTRACT_EXPLORE)

    assert _run(tool._structured_turnin_on_exhausted(**_exhaust_args(
        output_contract=envelope, contract_keys=st._CONTRACT_KEYS["inspect_code"]))) == ""
    assert _run(tool._structured_turnin_on_exhausted(**_exhaust_args(
        output_contract=debug_contract, contract_keys=()))) == ""
    assert calls == []

    assert _run(tool._structured_turnin_on_exhausted(**_exhaust_args(
        output_contract=debug_contract,
        contract_keys=st._CONTRACT_KEYS["debug_test"]))) == '{"status": "partial"}'
    assert _run(tool._structured_turnin_on_exhausted(**_exhaust_args(
        output_contract=explore,
        contract_keys=st._CONTRACT_KEYS["explore"]))) == '{"status": "partial"}'
    assert calls == [debug_contract, explore]


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class _FakeLLM:
    def __init__(self, payload="", delay=0.05):
        self.payload = payload
        self.delay = delay
        self.contract_calls = 0

    async def stream_chat_with_tools(self, messages=None, tools=None, model=None,
                                     api_key=None, base_url=None,
                                     api_format="chat_completions",
                                     cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        if tools:
            await asyncio.sleep(self.delay)
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c1",
                "type": "function",
                "function": {
                    "name": "file_read",
                    "arguments": json.dumps({"path": "__nope__.txt"}),
                },
            }])
            yield ("usage", usage)
            return
        self.contract_calls += 1
        yield ("content", str(self.payload))
        yield ("usage", usage)


class _StreamErrorLLM:
    def __init__(self, payload):
        self.payload = payload
        self.contract_calls = 0

    async def stream_chat_with_tools(self, messages=None, tools=None, model=None,
                                     api_key=None, base_url=None,
                                     api_format="chat_completions",
                                     cancel_event=None, **kwargs):
        if tools:
            yield ("content", "先读文件说明计划：")
            raise RuntimeError("模拟流式错误")
        self.contract_calls += 1
        yield ("content", str(self.payload))
        yield ("usage", {"prompt_tokens": 1, "completion_tokens": 1})


def _env(llm):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_turnin_")
    ws = _FakeWs()
    set_request_context(
        ws=ws,
        llm_manager=llm,
        memory=MemoryManager(data_dir=tmp),
        config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main",
        workspace=tmp,
    )
    return ws


def _run_subtask(monkeypatch, tmp_path, llm, contract, keys, **overrides):
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    _env(llm)
    kwargs = dict(role="worker", goal="跑用例", output_contract=contract,
                  contract_keys=list(keys), timeout_s=0.02)
    kwargs.update(overrides)
    return _run(SubtaskTool().execute(**kwargs))


_DEBUG_PAYLOAD = json.dumps({
    "status": "partial",
    "summary": "2/3 用例通过，第 3 个未见结果",
    "cases": [
        {"id": "1", "description": "d1", "passed": True, "evidence": "pytest 退出码 0"},
        {"id": "2", "description": "d2", "passed": False, "evidence": ""},
    ],
    "changed_files": [],
    "evidence": [{"kind": "command", "detail": "pytest 2 passed 1 failed", "source": "退出码 1"}],
    "errors": ["用例 3 未跑"],
})


def test_budget_exhausted_debug_test_contract_goes_structured(monkeypatch, tmp_path):
    """debug_test 契约预算耗尽 → 结构化交卷（partial + 用例表）并同时申请续跑。"""
    from backend.tools import semantic_tasks as st

    r = _run_subtask(monkeypatch, tmp_path, _FakeLLM(payload=_DEBUG_PAYLOAD),
                     st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST),
                     st._CONTRACT_KEYS["debug_test"])

    assert r.data.get("status") == "extension_request"
    assert r.data.get("extension_status") == "partial"
    assert r.data.get("resumable") is True
    env = st._extract_contract("debug_test", r.data.get("result") or "")
    assert env is not None
    assert env["status"] == "partial"
    assert len(env["cases"]) == 2


def test_budget_exhausted_envelope_contract_still_extension(monkeypatch, tmp_path):
    """任务信封契约预算耗尽 → 仍走延期申请（resume 续跑能力不受影响）。"""
    from backend.tools import semantic_tasks as st

    r = _run_subtask(monkeypatch, tmp_path, _FakeLLM(payload=""),
                     st._contract_or("task-envelope", st._CONTRACT_TASK_ENVELOPE),
                     st._CONTRACT_KEYS["inspect_code"])

    assert r.data.get("status") == "extension_request"
    assert r.data.get("resumable") is True


def test_stream_error_interrupt_falls_back_to_turnin(monkeypatch, tmp_path):
    """流式错误中断（已有正文）→ 补一次交卷轮，契约 JSON 被采用。"""
    from backend.tools import semantic_tasks as st

    payload = json.dumps({
        "status": "failed",
        "summary": "流式错误前的产出如实交卷",
        "cases": [{"id": "1", "description": "d1", "passed": False, "evidence": ""}],
        "changed_files": [],
        "evidence": [{"kind": "command", "detail": "未见命令输出", "source": "无"}],
        "errors": ["LLM 流式错误中断"],
    })
    llm = _StreamErrorLLM(payload=payload)
    r = _run_subtask(monkeypatch, tmp_path, llm,
                     st._contract_or("debug-test", st._CONTRACT_DEBUG_TEST),
                     st._CONTRACT_KEYS["debug_test"], timeout_s=300)

    assert llm.contract_calls == 1
    env = st._extract_contract("debug_test", r.data.get("result") or "")
    assert env is not None
    assert env["status"] == "failed"


def test_semantic_contract_trace_payload(monkeypatch):
    """semantic_contract 埋点带 reason 分类与 task_id（含 contextvar 回退）。"""
    from backend.core.context import subtask_task_id_var
    from backend.tools import semantic_tasks as st
    import backend.trace as trace_mod

    events = []
    monkeypatch.setattr(trace_mod, "trace_event",
                        lambda kind, **kw: events.append((kind, kw)))

    good = st._extract_contract(
        "debug_test", '{"status": "completed", "summary": "s", "cases": []}', task_id="t-1")
    assert good is not None
    assert events[-1][0] == "semantic_contract"
    assert events[-1][1]["reason"] == "ok"
    assert events[-1][1]["ok"] is True
    assert events[-1][1]["task_id"] == "t-1"
    assert events[-1][1]["want_keys"] == ["status", "summary", "cases"]

    st._extract_contract("debug_test", '{"status": "completed", "summary": "s"}')
    assert events[-1][1]["reason"] == "missing_keys"
    assert events[-1][1]["got_keys"] == ["status", "summary"]

    st._extract_contract("debug_test", "没有 JSON 的叙述文本")
    assert events[-1][1]["reason"] == "no_json"
    assert events[-1][1]["ok"] is False

    token = subtask_task_id_var.set("t-var")
    try:
        st._extract_contract("debug_test", "解释性文本，未按契约交卷")
    finally:
        subtask_task_id_var.reset(token)
    assert events[-1][1]["task_id"] == "t-var"


def test_debug_test_judge_reason_classification(monkeypatch):
    """debug_test 判负原因分类：status/errors/缺用例/空用例表/用例未通过。"""
    from backend.tools import semantic_tasks as st
    import backend.trace as trace_mod

    events = []
    monkeypatch.setattr(trace_mod, "trace_event",
                        lambda kind, **kw: events.append((kind, kw)))

    cases = [{"id": "1"}, {"id": "2"}]
    st._trace_debug_test_judge("t-9", "partial", [], cases, [], cases, set())
    assert events[-1][0] == "debug_test_judge"
    assert events[-1][1]["reason"] == "status_not_completed"
    assert events[-1][1]["task_id"] == "t-9"

    st._trace_debug_test_judge("t-9", "completed", ["boom"], cases, cases, [], {"1"})
    assert events[-1][1]["reason"] == "errors_present"

    st._trace_debug_test_judge("t-9", "completed", [], cases, cases, cases, set())
    assert events[-1][1]["reason"] == "cases_missing"
    assert events[-1][1]["missing_ids"] == ["1", "2"]

    st._trace_debug_test_judge("t-9", "completed", [], [], [], [], set())
    assert events[-1][1]["reason"] == "cases_empty"

    st._trace_debug_test_judge("t-9", "completed", [], [], [{"id": "1"}], [], set())
    assert events[-1][1]["reason"] == "case_not_passed_or_no_evidence"
