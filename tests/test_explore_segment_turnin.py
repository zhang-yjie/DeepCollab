# -*- coding: utf-8 -*-
"""分段交卷 + 收尾独立配额机制单测（FakeLLM/FakeWs，无真实 LLM 调用）。"""

import asyncio
import json
import os
import sys
import tempfile
import time

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)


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

_EXPLORE_CONTRACT = (
    '{"status": "completed|partial|failed|blocked", '
    '"summary": "结论文本", '
    '"findings": [{"claim": "c", "confidence": "high", '
    '"evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}]}], '
    '"open_questions": ["q"], '
    '"evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}], '
    '"errors": []}'
)

_PARTIAL_PAYLOAD = json.dumps({
    "status": "partial",
    "summary": "查到一半",
    "findings": [{"claim": "c1", "confidence": "high",
                  "evidence": [{"path": "a.py", "lines": "1-2", "detail": "d"}]}],
    "open_questions": ["q1"],
    "evidence": [{"kind": "file", "detail": "d", "source": "a.py:1"}],
    "errors": ["还没查完 b.py"],
}, ensure_ascii=False)


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class ScriptedLLM:

    def __init__(self, contract_texts, tool_delay=0.05):
        self.contract_texts = list(contract_texts)
        self.tool_delay = tool_delay
        self.contract_prompts = []

    async def stream_chat_with_tools(self, messages=None, tools=None, model=None,
                                     api_key=None, base_url=None,
                                     api_format="chat_completions",
                                     cancel_event=None, **kwargs):
        usage = {"prompt_tokens": 10, "completion_tokens": 5}
        if tools:
            await asyncio.sleep(self.tool_delay)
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
        self.contract_prompts.append(
            "\n".join(str(m.get("content") or "") for m in (messages or [])
                      if isinstance(m, dict))
        )
        idx = len(self.contract_prompts) - 1
        text = self.contract_texts[idx] if idx < len(self.contract_texts) else ""
        yield ("content", text)
        yield ("usage", usage)


def _env(llm, cfg=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_seg_")
    ws = FakeWs()
    set_request_context(
        ws=ws,
        llm_manager=llm,
        memory=MemoryManager(data_dir=tmp),
        config=json.loads(json.dumps(cfg or _CFG)),
        parent_conv_id="main",
        workspace=tmp,
    )
    return ws


def _run(monkeypatch, tmp_path, llm, **overrides):
    from backend.tools.subtask_tool import SubtaskTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    _env(llm, overrides.pop("cfg", None))
    kwargs = dict(
        role="worker",
        goal="explore question",
        output_contract=_EXPLORE_CONTRACT,
        contract_keys=["status", "summary", "evidence", "errors"],
        timeout_s=0.02,
    )
    kwargs.update(overrides)
    return asyncio.run(SubtaskTool().execute(**kwargs))


def test_segment_ratio_and_turnin_budget_defaults():
    """分段比例/收尾配额：默认值、配置覆盖、非法值回退、越界夹紧。"""
    from backend.tools import subtask_tool as st

    assert st._segment_ratio(None) == 0.7
    assert st._segment_ratio({"guards": {"subtask_segment_ratio": 0.5}}) == 0.5
    assert st._segment_ratio({"guards": {"subtask_segment_ratio": 0}}) == 0.0
    assert st._segment_ratio({"guards": {"subtask_segment_ratio": "x"}}) == 0.7
    assert st._segment_ratio({"guards": {"subtask_segment_ratio": 5}}) == 0.9

    assert st._turnin_budget_s(None) == 180.0
    assert st._turnin_budget_s({"guards": {"subtask_turnin_budget_s": 240}}) == 240.0
    assert st._turnin_budget_s({"guards": {"subtask_turnin_budget_s": 0}}) == 60.0
    assert st._turnin_budget_s({"guards": {"subtask_turnin_budget_s": "x"}}) == 180.0


def test_hard_timeout_includes_turnin_quota():
    """外层硬超时 = 预算 + 单轮溢出 120s + 收尾配额（默认 180s）。"""
    from backend.tools import subtask_tool as st

    assert st._hard_timeout_s(600) == 900.0
    assert st._hard_timeout_s(0.02) == 300.02
    assert st._hard_timeout_s(
        600, {"guards": {"subtask_turnin_budget_s": 240}}) == 960.0
    assert st._hard_timeout_s("bad") == 300.0


def test_segment_applicable_only_for_findings_contracts():
    """分段只对「带 status + findings、不带 cases」的契约生效（explore 族）。"""
    from backend.tools import subtask_tool as st
    from backend.tools import semantic_tasks as sm

    keys = ["status", "summary", "evidence", "errors"]
    assert st._segment_turnin_applicable(sm._CONTRACT_EXPLORE, keys) is True
    assert st._segment_turnin_applicable(sm._CONTRACT_EXPLORE, []) is False
    assert st._segment_turnin_applicable(
        sm._CONTRACT_DEBUG_TEST, sm._CONTRACT_KEYS["debug_test"]) is False
    assert st._segment_turnin_applicable(sm._CONTRACT_TASK_ENVELOPE, keys) is False


def test_turnin_quota_short_threshold():
    """收尾配额判断：无 deadline 一律 False，剩余不足 60s 为 True。"""
    from backend.tools import subtask_tool as st

    assert st._turnin_quota_short(0) is False
    assert st._turnin_quota_short(time.monotonic() + 600) is False
    assert st._turnin_quota_short(time.monotonic() + 5) is True


def test_segment_turnin_returns_partial_with_resume(monkeypatch, tmp_path):
    """预算用掉 70% → 分段交卷返回 partial 结论 + 可续跑提示。"""
    from backend.tools.semantic_tasks import _extract_contract

    llm = ScriptedLLM([_PARTIAL_PAYLOAD])
    r = _run(monkeypatch, tmp_path, llm)

    assert len(llm.contract_prompts) == 1
    assert "分段交卷节点" in llm.contract_prompts[0]
    assert r.data.get("status") == "extension_request"
    assert r.data.get("extension_status") == "partial"
    assert "分段" in (r.data.get("extension_reason") or "")
    assert r.data.get("resumable") is True
    env = _extract_contract("explore", r.data.get("result") or "")
    assert env is not None
    assert env["status"] == "partial"
    assert env["findings"]


def test_segment_turnin_skipped_when_ratio_disabled(monkeypatch, tmp_path):
    """guards.subtask_segment_ratio=0 → 不分段，走预算耗尽路径（行为与旧版一致）。"""
    cfg = json.loads(json.dumps(_CFG))
    cfg["guards"]["subtask_segment_ratio"] = 0
    llm = ScriptedLLM(["{}", json.dumps({
        "status": "running", "progress": "p", "reason": "r", "estimate_s": 30,
    })])
    r = _run(monkeypatch, tmp_path, llm, cfg=cfg)

    assert llm.contract_prompts
    assert "分段交卷节点" not in llm.contract_prompts[0]
    assert r.data.get("status") == "extension_request"
    assert r.data.get("extension_status") == "running"


def test_segment_failure_falls_back_to_budget_extension(monkeypatch, tmp_path):
    """分段交卷失败 → 继续正常流程，最终仍返回延期申请（不破坏旧行为）。"""
    llm = ScriptedLLM(["不是契约的文本", "{}", ""])
    r = _run(monkeypatch, tmp_path, llm)

    assert "分段交卷节点" in llm.contract_prompts[0]
    assert len(llm.contract_prompts) >= 3
    assert r.data.get("status") == "extension_request"
    assert r.data.get("extension_status") in ("running", "blocked")


def test_short_turnin_quota_skips_second_round(monkeypatch, tmp_path):
    """收尾配额不足 → 跳过第二次 LLM 收尾，直接返回可续跑延期信封。"""
    from backend.tools import subtask_tool as st

    monkeypatch.setattr(st, "_TURNIN_RETRY_MIN_REMAINING", 10 ** 9)
    llm = ScriptedLLM(["不是契约的文本", "{}", "不该被调用"])
    r = _run(monkeypatch, tmp_path, llm)

    assert len(llm.contract_prompts) == 2
    assert r.data.get("status") == "extension_request"
    assert "收尾配额不足" in (r.data.get("extension_reason") or "")
    assert r.data.get("resumable") is True


def test_timeout_message_uses_hard_timeout(monkeypatch, tmp_path):
    """外层硬超时路径的超时文案使用实际总上限（budget 600 → 900 秒）。"""
    from backend.tools.subtask_tool import SubtaskTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    _env(ScriptedLLM([], tool_delay=0))

    async def _fake_wait_for(coro, timeout=None, *a, **kw):
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", _fake_wait_for)
    r = asyncio.run(SubtaskTool().execute(
        role="worker", goal="长探索任务", execution_timeout_s=600))

    assert not r.success
    assert "900 秒兜底" in (r.message or "")
    assert r.data.get("resumable") is True


def test_summary_prompt_segment_variant(tmp_path, monkeypatch):
    """_summarize_on_budget_exhausted 分段提示词：说明节点语义与续跑，不写「预算已用尽」。"""
    from backend.tools.subtask_tool import SubtaskTool

    llm = ScriptedLLM([_PARTIAL_PAYLOAD])
    ws = _env(llm)
    sealed = asyncio.run(SubtaskTool()._summarize_on_budget_exhausted(
        "conv_s", "task_s", [{"role": "system", "content": "sys"}],
        llm, ws, "m", "k", "http://x", "chat_completions", "deepseek", "none", 210.0,
        output_contract=_EXPLORE_CONTRACT,
        contract_keys=("status", "summary", "evidence", "errors"),
        segment_ratio=0.7,
    ))

    prompt = llm.contract_prompts[-1]
    assert "分段交卷节点" in prompt
    assert "70%" in prompt
    assert "续跑" in prompt
    assert "预算已用尽" not in prompt
    assert sealed
    assert json.loads(sealed)["status"] == "partial"
