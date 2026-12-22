import asyncio
import json
import logging
import os
import sys
import tempfile

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from backend.tools.subtask_tool import (
    SubtaskTool,
    _attach_original_result,
    _turnin_deep_reject,
    subtask_finalize_prompt_var,
)


_CFG = {
    "permission_mode": "yolo",
    "roles": {"worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{
        "id": "deepseek",
        "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1",
        "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300},
}

_DEBUG_CONTRACT = (
    '输出恰好一个 JSON：{"status": "completed|partial|failed|blocked", "summary": "摘要", '
    '"cases": [{"id": "1", "passed": true, "evidence": "命令+退出码"}]}'
)

_KEYS = ("status", "summary", "cases")


def _run(coro):
    return asyncio.run(coro)


def _turnin_args(**overrides):
    base = dict(
        conv_id="conv_h",
        task_id="task_h",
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
        output_contract=_DEBUG_CONTRACT,
        end_reason=None,
        contract_keys=_KEYS,
    )
    base.update(overrides)
    return base


def _log_text(caplog) -> str:
    return "\n".join(r.message for r in caplog.records)


def _case_payload(status="completed", evidence="pytest -q 退出码 0", passed=True, errors=None):
    data = {
        "status": status,
        "summary": "逐用例结论",
        "cases": [{"id": "1", "description": "跑用例", "passed": passed, "evidence": evidence}],
    }
    if errors is not None:
        data["errors"] = errors
    return json.dumps(data, ensure_ascii=False)


def test_contract_block_is_last_and_finalize_prompt_is_slim(monkeypatch):
    from backend.core.context import reset_turn_state, set_request_context
    from backend.memory.store import MemoryManager
    from backend.orchestration.delegate import delegate_depth_var, subtask_role_var

    tmp = tempfile.mkdtemp(prefix="dc_finalize_")
    mm = MemoryManager(data_dir=tmp)
    parent = mm.create_conversation()["id"]
    captured = {}

    async def run():
        reset_turn_state()
        set_request_context(
            ws=None, llm_manager=None, memory=mm,
            config=json.loads(json.dumps(_CFG)),
            parent_conv_id=parent, workspace=tmp,
        )
        tool = SubtaskTool()
        original = tool._stream_subtask

        async def fake_stream(*args, **kwargs):
            captured["system_prompt"] = args[2]
            captured["finalize_prompt"] = subtask_finalize_prompt_var.get()
            return ("done", {"total_tokens": 0}, [], "", None, "")

        tool._stream_subtask = fake_stream
        tok1 = delegate_depth_var.set(0)
        tok2 = subtask_role_var.set("")
        try:
            r = await tool.execute(
                role="worker", goal="跑用例", output_contract=_DEBUG_CONTRACT,
                contract_keys=list(_KEYS),
            )
        finally:
            tool._stream_subtask = original
            delegate_depth_var.reset(tok1)
            subtask_role_var.reset(tok2)
        assert r.success, r.message

    _run(run())

    sp = captured["system_prompt"]
    assert "## 输出契约" in sp
    assert sp.rstrip().endswith(_DEBUG_CONTRACT)
    assert sp.index("## 输出契约") > sp.index("工具指引")

    fp = captured["finalize_prompt"]
    assert "## 交卷轮（本轮无工具）" in fp
    assert fp.rstrip().endswith(_DEBUG_CONTRACT)
    assert "跑用例" in fp
    for noise in ("工具指引", "输出体积管理", "## 权限模式：yolo", "命令执行环境"):
        assert noise not in fp, f"收尾轮精简提示不应含 {noise}"


def test_contract_round_replaces_system_prompt_with_finalize_prompt():
    tool = SubtaskTool()
    seen = {}

    class _LLM:
        async def stream_chat_with_tools(self, messages, **kwargs):
            seen["messages"] = messages
            yield ("content", '{"status": "completed"}')

    tok = subtask_finalize_prompt_var.set("精简提示 + 契约段")
    try:
        text = _run(tool._contract_round(
            "c", "t",
            [{"role": "system", "content": "完整系统提示"}, {"role": "user", "content": "目标"}],
            _LLM(), None, "m", "k", "b", "chat_completions", "p", "none", "交卷提示",
        ))
    finally:
        subtask_finalize_prompt_var.reset(tok)

    assert text == '{"status": "completed"}'
    msgs = seen["messages"]
    assert msgs[0] == {"role": "system", "content": "精简提示 + 契约段"}
    assert msgs[1] == {"role": "user", "content": "目标"}
    assert msgs[-1] == {"role": "system", "content": "交卷提示"}


def test_contract_round_keeps_system_prompt_without_finalize_var():
    tool = SubtaskTool()
    seen = {}

    class _LLM:
        async def stream_chat_with_tools(self, messages, **kwargs):
            seen["messages"] = messages
            yield ("content", "ok")

    _run(tool._contract_round(
        "c", "t", [{"role": "system", "content": "完整系统提示"}],
        _LLM(), None, "m", "k", "b", "chat_completions", "p", "none", "交卷提示",
    ))
    assert seen["messages"][0] == {"role": "system", "content": "完整系统提示"}


def test_turnin_retries_when_case_evidence_missing(caplog, monkeypatch):
    tool = SubtaskTool()
    prompts = []

    async def fake_contract_round(self, *args, **kwargs):
        prompts.append(args[11])
        if len(prompts) == 1:
            return _case_payload(evidence="")
        return _case_payload(evidence="pytest -q 退出码 0，1 passed")

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args()))

    data = json.loads(r)
    assert data["cases"][0]["evidence"] == "pytest -q 退出码 0，1 passed"
    assert "case_evidence_missing" in _log_text(caplog)
    assert "补上真实证据" in prompts[1]


def test_turnin_rejects_completed_with_errors(caplog, monkeypatch):
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return _case_payload(errors=["用例 2 未见结果"])

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args()))

    assert r == _turnin_args()["full_response"]
    assert len(calls) == 2
    assert "status_errors_conflict" in _log_text(caplog)


def test_turnin_rejects_completed_with_failed_case(caplog, monkeypatch):
    tool = SubtaskTool()

    async def fake_contract_round(self, *args, **kwargs):
        return _case_payload(passed=False, evidence="")

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args()))

    assert r == _turnin_args()["full_response"]
    assert "status_cases_conflict" in _log_text(caplog)


def test_turnin_triggered_by_original_deep_defect_and_original_kept(caplog, monkeypatch):
    tool = SubtaskTool()
    original = _case_payload(evidence="")

    async def fake_contract_round(self, *args, **kwargs):
        return _case_payload(evidence="pytest -q 退出码 0，1 passed")

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args(full_response=original)))

    data = json.loads(r)
    assert data["cases"][0]["evidence"] == "pytest -q 退出码 0，1 passed"
    assert data["original_result"] == original
    assert "turnin contract needed" in _log_text(caplog)


def test_turnin_skipped_when_original_passes_deep_judge(caplog, monkeypatch):
    tool = SubtaskTool()
    calls = []

    async def fake_contract_round(self, *args, **kwargs):
        calls.append(1)
        return "{}"

    monkeypatch.setattr(SubtaskTool, "_contract_round", fake_contract_round)
    raw = _case_payload(evidence="pytest -q 退出码 0")
    with caplog.at_level(logging.INFO, logger="backend.tools.subtask_tool"):
        r = _run(tool._maybe_turnin_contract(**_turnin_args(full_response=raw)))

    assert r == raw
    assert calls == []
    assert "turnin contract not needed" in _log_text(caplog)


def test_deep_reject_matrix():
    assert _turnin_deep_reject(
        {"status": "completed", "cases": [{"id": "1", "passed": True, "evidence": "e"}]}) == {}
    assert _turnin_deep_reject(
        {"status": "partial", "cases": [{"id": "1", "passed": False}]}) == {}
    assert _turnin_deep_reject({"status": "completed", "errors": ["x"]})["reason"] == (
        "status_errors_conflict")
    assert _turnin_deep_reject(
        {"status": "completed", "cases": [{"id": "1", "passed": False, "evidence": "e"}]}
    )["reason"] == "status_cases_conflict"
    assert _turnin_deep_reject({"status": "completed", "cases": []})["reason"] == (
        "case_evidence_missing")
    assert _turnin_deep_reject(
        {"status": "completed", "cases": [{"id": "1", "passed": True}]}
    )["reason"] == "case_evidence_missing"
    assert _turnin_deep_reject({"status": "completed"}) == {}


def test_attach_original_result_clips_and_skips_empty():
    long_text = "x" * 20000
    out = json.loads(_attach_original_result('{"status": "completed"}', long_text))
    assert "中略" in out["original_result"]
    assert len(out["original_result"]) < 9000
    assert json.loads(_attach_original_result('{"status": "completed"}', "")) == {
        "status": "completed"}
