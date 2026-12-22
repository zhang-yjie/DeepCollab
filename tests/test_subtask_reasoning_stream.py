import asyncio
import json
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "permission_mode": "ask",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300, "subtask_resume_max": 5},
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class ReasoningLLM:
    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("reasoning_start", None)
            yield ("reasoning", "先看")
            yield ("reasoning", "调用链")
            yield ("reasoning_end", None)
            yield ("usage", usage)
            yield ("tool_calls", [{
                "id": "call_1", "type": "function",
                "function": {"name": "file_read", "arguments": "{\"path\": \"not_exist.txt\"}"},
            }])
        else:
            yield ("reasoning_start", None)
            yield ("reasoning", "第二轮")
            yield ("reasoning_end", None)
            yield ("text", '{"status": "completed", "result": "完工结论"}')
            yield ("usage", usage)


def _env():
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_reason_")
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=ReasoningLLM(),
        memory=MemoryManager(data_dir=tmp), config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws


def test_subtask_reasoning_events_pushed():
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env()
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))
    assert r.success
    events = [p for p in ws.sent if p.get("type") == "subtask_reasoning"]
    assert events
    assert events[0].get("reset") is True
    resets = [e for e in events if e.get("reset")]
    assert len(resets) == 2
    text = "".join(e.get("content") or "" for e in events if not e.get("reset"))
    assert "先看" in text
    assert "调用链" in text
    assert "第二轮" in text
    assert all(e.get("task_id") for e in events)


def test_subtask_reasoning_is_high_freq():
    from backend import metrics
    from backend.trace import HIGH_FREQ_KINDS

    assert "subtask_reasoning" in HIGH_FREQ_KINDS
    before = dict(metrics._event_counts)
    metrics.count_event("subtask_reasoning")
    assert "subtask_reasoning" not in metrics._event_counts
    assert dict(metrics._event_counts) == before
