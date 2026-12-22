import asyncio
import json
import tempfile
from types import SimpleNamespace

import backend.orchestration.role_runner as role_runner
from backend.orchestration.state import PipelineState


_TOOL_SCHEMAS = [{
    "type": "function",
    "function": {
        "name": "fake_tool",
        "description": "fake tool for turn text tests",
        "parameters": {"type": "object", "properties": {"x": {"type": "integer"}}},
    },
}]


class _ScriptedLLM:
    def __init__(self, scripts):
        self._scripts = list(scripts)
        self.calls = 0

    async def stream_chat_with_tools(self, **kwargs):
        index = self.calls if self.calls < len(self._scripts) else len(self._scripts) - 1
        self.calls += 1
        for item in self._scripts[index]:
            yield item


def _tool_call(call_id="call-1", args=None):
    return [{
        "id": call_id,
        "type": "function",
        "function": {"name": "fake_tool", "arguments": json.dumps(args or {"x": 1})},
    }]


def _run_turn(scripts, tools):
    async def _inner():
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = SimpleNamespace(
                websocket=None,
                conv_id="conv-text-merge",
                llm_manager=_ScriptedLLM(scripts),
                memory=SimpleNamespace(data_dir=tmpdir),
                config={},
                workspace=tmpdir,
                project_info={},
                reasoning_effort="",
                steer_force_done=False,
            )
            rc = SimpleNamespace(
                role="main",
                model="test-model",
                api_key="test-key",
                base_url="http://127.0.0.1",
                api_format="chat_completions",
                provider_id="",
                reasoning_effort="",
            )
            state = PipelineState(conv_id="conv-text-merge")
            return await role_runner.run_role_turn(
                state, ctx, rc, [{"role": "user", "content": "开始"}], tools,
            )
    return asyncio.run(_inner())


def test_two_rounds_body_are_merged_in_order():
    scripts = [
        [("content", "第一段正文"), ("tool_calls", _tool_call()), ("finish_reason", "tool_calls")],
        [("content", "第二段正文"), ("finish_reason", "stop")],
    ]
    result = _run_turn(scripts, _TOOL_SCHEMAS)
    assert result["text"].strip() == "第一段正文\n\n第二段正文"


def test_single_round_body_unchanged():
    scripts = [[("content", "只有一段正文"), ("finish_reason", "stop")]]
    result = _run_turn(scripts, [])
    assert result["text"].strip() == "只有一段正文"


def test_tool_only_round_adds_no_empty_segment():
    scripts = [
        [("tool_calls", _tool_call()), ("finish_reason", "tool_calls")],
        [("content", "最终结论"), ("finish_reason", "stop")],
    ]
    result = _run_turn(scripts, _TOOL_SCHEMAS)
    assert result["text"].strip() == "最终结论"


def test_xml_leak_round_text_is_dropped():
    leak = (
        "前言\n<tool_calls>\n<invoke name=\"fake_tool\">\n"
        "<parameter name=\"x\" string=\"true\">1</parameter>\n</invoke>\n</tool_calls>"
    )
    scripts = [
        [("content", leak), ("finish_reason", "stop")],
        [("tool_calls", _tool_call()), ("finish_reason", "tool_calls")],
        [("content", "结论"), ("finish_reason", "stop")],
    ]
    result = _run_turn(scripts, _TOOL_SCHEMAS)
    assert "tool_calls" not in result["text"]
    assert "前言" not in result["text"]
    assert result["text"].strip() == "结论"
