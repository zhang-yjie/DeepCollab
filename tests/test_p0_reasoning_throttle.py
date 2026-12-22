# -*- coding: utf-8 -*-
"""v3.71（长思考 WS 断线根因修复）：后端 reasoning 推送节流回归测试。

长思考下每个 reasoning chunk 都 emit 一条 WS 消息 → 消息海量挤占 uvicorn
ping/pong 帧与前端渲染（断线根因）。修复：攒满 REASONING_BATCH_CHARS 或超
REASONING_BATCH_INTERVAL 合并 emit 一条，reasoning_end/content/流结束前
flush 残留。本测试验证 600 个 1 字符 chunk 合并为 3 条（256+256+88）且拼接
内容完整不丢——不再逐条 emit。
"""

import asyncio
import os
import sys
import tempfile
import time

import pytest

from conftest import _CFG, make_env

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


class ThrottleLLM:
    """产出 600 个 1 字符 reasoning chunk（模拟长思考密集流）。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("reasoning_start", "")
        for _ in range(600):
            yield ("reasoning", "x")
        yield ("reasoning_end", "")
        yield ("text", "done")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 600, "total_tokens": 610})


def _make_ctx(mm, ws, conv_id="c1"):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=ThrottleLLM(),
        config=_CFG,
        conv_id=conv_id,
        user_message="hi",
        workspace=os.path.join(tempfile.gettempdir(), "dc_throttle"),
    )


@pytest.mark.asyncio
async def test_reasoning_push_throttled(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn
    from backend.orchestration.state import PipelineState

    mm, st, ws = make_env(str(tmp_path))
    ctx = _make_ctx(mm, ws)
    state = PipelineState(conv_id="c1", started_at=int(time.time()))
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])

    reasoning_events = [e for e in ws.sent if e.get("type") == "reasoning"]
    
    assert len(reasoning_events) == 3, f"节流未生效：reasoning 消息数={len(reasoning_events)}"
    joined = "".join(e.get("delta", "") for e in reasoning_events)
    assert joined == "x" * 600, f"节流合并丢内容：len={len(joined)}"
    assert result.get("text") == "done"
    assert state.abort_reason is None
