# -*- coding: utf-8 -*-
"""同一次 LLM 调用内思考/正文高频交替 → 复用同一 seg_id（思考分段收敛）。

big-pickle 等模型会以 reasoning/content 交替形式吐流，客户端每次交替都重新
yield reasoning_start。修复前 role_runner 对每个 reasoning_start 生成新
seg_id，前端「新 seg_id=新分段」契约把思考拆成逐词碎片块；修复后调用内首个
reasoning_start 开段，后续交替复用同一 seg_id 且不重发 reasoning_start。
跨调用（重试/工具轮次/角色轮次）仍各自新开分段，多段思考契约不变。
"""

import os
import sys
import tempfile
import time

import pytest

from conftest import _CFG, make_env

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


class AlternatingLLM:
    """模拟思考/正文高频交替流：两次思考相位夹一段正文。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("reasoning_start", "")
        yield ("reasoning", "思考甲")
        yield ("reasoning_end", "")
        yield ("content", "正文一")
        yield ("reasoning_start", "")
        yield ("reasoning", "思考乙")
        yield ("reasoning_end", "")
        yield ("content", "正文二")
        yield ("text", "正文一正文二")
        yield ("tool_calls", [])
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20})


def _make_ctx(mm, ws, conv_id="c1"):
    from backend.orchestration.fsm import FsmContext

    return FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=AlternatingLLM(),
        config=_CFG,
        conv_id=conv_id,
        user_message="hi",
        workspace=os.path.join(tempfile.gettempdir(), "dc_seg_coalesce"),
    )


@pytest.mark.asyncio
async def test_alternating_stream_reuses_single_seg_id(tmp_path):
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn
    from backend.orchestration.state import PipelineState

    mm, st, ws = make_env(str(tmp_path))
    ctx = _make_ctx(mm, ws)
    state = PipelineState(conv_id="c1", started_at=int(time.time()))
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])

    starts = [e for e in ws.sent if e.get("type") == "reasoning_start"]
    assert len(starts) == 1, f"交替流未收敛：reasoning_start 次数={len(starts)}"
    seg_events = [e for e in ws.sent if e.get("type") in ("reasoning_start", "reasoning", "reasoning_end")]
    seg_ids = {e.get("seg_id") for e in seg_events}
    assert seg_ids and None not in seg_ids and len(seg_ids) == 1, f"分段 id 不统一：{seg_ids}"
    joined = "".join(e.get("delta", "") for e in ws.sent if e.get("type") == "reasoning")
    assert joined == "思考甲思考乙", f"思考内容丢失或变形：{joined!r}"
    assert result.get("text") == "正文一正文二"
    assert state.abort_reason is None
