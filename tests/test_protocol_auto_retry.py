# -*- coding: utf-8 -*-
"""工具协议异常自动续跑（v3.6x）——main.py 层续跑机制单元测试。

背景：LLM 输出 DSML/XML 泄漏且 run_role_turn 内部两阶段重试未恢复时，
旧行为直接把 turn 标记 abort（llm_error/internal_error），用户必须手动输入
"继续"才能恢复。v3.6x 在 _run_chat_turn 的 step 循环外层捕获
ToolProtocolError，自动注入纠正提示并继续 step（有边界：
MAX_PROTOCOL_AUTO_RETRIES 次），同时从 checkpoint journal 提取已执行
工具结果注入，避免模型重复执行。
"""
import asyncio
import json
import os
import time

import pytest

from backend.main import (
    MAX_PROTOCOL_AUTO_RETRIES,
    _build_protocol_retry_prompt,
    _journal_progress_summary,
)


def test_build_protocol_retry_prompt_contains_guidance():
    prompt = _build_protocol_retry_prompt("读一下 x.py", 1, MAX_PROTOCOL_AUTO_RETRIES, "")
    assert "结构化 tool_calls" in prompt
    assert "读一下 x.py" in prompt
    assert f"1/{MAX_PROTOCOL_AUTO_RETRIES}" in prompt
    assert "XML/DSML" in prompt


def test_build_protocol_retry_prompt_includes_progress():
    progress = "- file_read: 内容: xxx"
    prompt = _build_protocol_retry_prompt("任务", 2, 2, progress)
    assert "file_read" in prompt
    assert "不要重复执行" in prompt


def test_journal_progress_summary_extracts_done_tools(tmp_path, monkeypatch):
    from backend.orchestration.checkpoint import CheckpointManager
    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "get_data_dir", lambda: str(tmp_path))
    ckpt = CheckpointManager(str(tmp_path), "c-auto", {})
    os.makedirs(ckpt.base_dir, exist_ok=True)
    with open(ckpt.journal_path, "w", encoding="utf-8") as f:
        f.write(json.dumps({"role": "assistant", "content": "", "tool_calls": [
            {"id": "c1", "function": {"name": "file_read", "arguments": "{}"}}]}) + "\n")
        f.write(json.dumps({"role": "tool", "tool_call_id": "c1", "name": "file_read",
                            "content": "内容: 42", "status": "done"}) + "\n")
        f.write(json.dumps({"role": "assistant", "content": "<tool_calls>泄漏", "tool_calls": []}) + "\n")
        f.write(json.dumps({"role": "tool", "tool_call_id": "c2", "name": "command",
                            "content": "失败", "status": "error"}) + "\n")
    summary = _journal_progress_summary("c-auto")
    assert "file_read" in summary
    assert "内容: 42" in summary
    assert "泄漏" not in summary
    assert "失败" not in summary


@pytest.mark.asyncio
async def test_run_turn_with_protocol_retry_auto_continues(tmp_path, monkeypatch):
    """step 第一次抛 ToolProtocolError → 自动续跑注入纠正提示 → 第二次正常完成。"""
    from backend.main import _run_turn_with_protocol_retry
    from backend.orchestration.role_runner import ToolProtocolError

    calls = {"n": 0}

    async def _step(state, ctx, store):
        calls["n"] += 1
        if calls["n"] == 1:
            raise ToolProtocolError("DSML/XML 工具调用未恢复")
        state.turn_done = True

    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "step", _step)

    class _State:
        def __init__(self):
            self.conv_id = "c-auto"
            self.abort_reason = None
            self.turn_done = False
            self.gate = None
            self.stop_requested = False
            self.stop_reason = None

    class _Ctx:
        def __init__(self):
            self.user_message = "读一下 x.py"

    class _Store:
        def __init__(self):
            self.saved = 0

        def save(self, state):
            self.saved += 1

    state = _State()
    ctx = _Ctx()
    st = _Store()
    retries = await _run_turn_with_protocol_retry(state, ctx, st, str(tmp_path), "读一下 x.py")
    assert retries == 1
    assert calls["n"] == 2
    assert "结构化 tool_calls" in ctx.user_message
    assert st.saved >= 1


@pytest.mark.asyncio
async def test_run_turn_with_protocol_retry_boundary(tmp_path, monkeypatch):
    """连续泄漏超过边界 → ToolProtocolError 逃逸（不无限续跑）。"""
    from backend.main import _run_turn_with_protocol_retry
    from backend.orchestration.role_runner import ToolProtocolError

    async def _step(state, ctx, store):
        raise ToolProtocolError("DSML/XML 工具调用未恢复")

    import backend.main as main_mod

    monkeypatch.setattr(main_mod, "step", _step)

    class _State:
        def __init__(self):
            self.conv_id = "c-auto"
            self.abort_reason = None
            self.turn_done = False
            self.gate = None
            self.stop_requested = False
            self.stop_reason = None

    class _Ctx:
        def __init__(self):
            self.user_message = "读一下 x.py"

    class _Store:
        def save(self, state):
            pass

    with pytest.raises(ToolProtocolError):
        await _run_turn_with_protocol_retry(
            _State(), _Ctx(), _Store(), str(tmp_path), "读一下 x.py",
        )
