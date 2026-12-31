import asyncio
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from backend.orchestration.role_runner import (
    _strip_thinking_blocks,
    _strip_thinking_stream,
)


def test_strip_full_block_keeps_surrounding_text():
    text = "第一段\n\n<thinking>内部推理</thinking>\n\n第二段"
    assert _strip_thinking_blocks(text) == "第一段\n\n第二段"


def test_strip_multiple_blocks_between_paragraphs():
    text = "开头\n\n<thinking>一</thinking>\n\n<thinking>二</thinking>\n\n结尾"
    assert _strip_thinking_blocks(text) == "开头\n\n结尾"


def test_strip_unclosed_block_drops_tail():
    assert _strip_thinking_blocks("结论<thinking>未闭合内容") == "结论"
    assert _strip_thinking_blocks("<thinking>整段未闭合") == ""


def test_strip_orphan_close_tag_removed():
    assert _strip_thinking_blocks("甲</thinking>乙") == "甲乙"


def test_strip_no_tag_returns_original():
    for text in ("普通正文", "a < b 的表达式", "示例 <template> 不受影响", "", "  正文\n\n"):
        assert _strip_thinking_blocks(text) == text


def test_strip_idempotent():
    once = _strip_thinking_blocks("前<thinking>x</thinking>后")
    assert once == "前后"
    assert _strip_thinking_blocks(once) == once


def test_stream_holds_partial_tag_suffix():
    assert _strip_thinking_stream("abc<thi") == "abc"
    assert _strip_thinking_stream("abc<") == "abc"
    assert _strip_thinking_stream("abc</think") == "abc"
    assert _strip_thinking_stream("abc<thinking>") == "abc"


def test_stream_monotonic_no_leak():
    raw = "开头<thinking>**Planning**秘密</thinking>中间<thinking>再想</thinking>结尾"
    prev = ""
    for i in range(1, len(raw) + 1):
        visible = _strip_thinking_stream(raw[:i])
        assert visible.startswith(prev), f"i={i} 可见文本回退: {prev!r} -> {visible!r}"
        assert "Planning" not in visible and "再想" not in visible
        prev = visible
    assert prev == "开头中间结尾"
    assert _strip_thinking_blocks(raw) == "开头中间结尾"


def test_stream_real_sample_style_consecutive_blocks():
    raw = (
        "手机主持的主要流程已经写好，结案后可以逐人翻看两晚的密报。\n\n"
        "<thinking>**Reviewing time constraints**</thinking>\n\n"
        "<thinking>**Designing night cycles**</thinking>\n\n"
        "5 人示例在网页里跑出了和故事一致的结果。"
    )
    visible = _strip_thinking_stream(raw)
    assert "Reviewing time constraints" not in visible
    assert "Designing night cycles" not in visible
    assert visible.startswith("手机主持的主要流程已经写好")
    assert visible.endswith("5 人示例在网页里跑出了和故事一致的结果。")
    assert _strip_thinking_blocks(raw) == (
        "手机主持的主要流程已经写好，结案后可以逐人翻看两晚的密报。\n\n"
        "5 人示例在网页里跑出了和故事一致的结果。"
    )


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


class _ThinkingLLM:
    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        slices = [
            "先说结论。\n\n<think",
            "ing>**Planning**不该出现的思考</thinking>\n\n",
            "正文继续。",
        ]
        for s in slices:
            yield ("content", s)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


@pytest.mark.asyncio
async def test_run_role_turn_strips_thinking_from_push_and_text(tmp_path):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext, build_role_context
    from backend.orchestration.state import PipelineState
    from backend.orchestration.role_runner import run_role_turn

    cfg = {
        "guards": {"max_tool_iters": 5, "max_tool_input_tokens": 500000},
        "roles": {
            "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        },
        "providers": [{"id": "deepseek", "api_key": "sk-test",
                       "base_url": "https://api.deepseek.com/v1",
                       "api_format": "chat_completions"}],
    }
    mm = MemoryManager(data_dir=str(tmp_path))
    PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=_ThinkingLLM(), config=cfg,
        conv_id="c-thinking", user_message="hi", workspace=str(tmp_path),
    )
    state = PipelineState(conv_id="c-thinking")
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    tokens = "".join(e.get("delta", "") for e in ws.sent if e.get("type") == "token")
    assert "Planning" not in tokens
    assert "<thinking>" not in tokens
    assert tokens.startswith("先说结论。")
    assert tokens.endswith("正文继续。")
    assert result["text"] == "先说结论。\n\n正文继续。"
    assert "Planning" not in result["text"]
