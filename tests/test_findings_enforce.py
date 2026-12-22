# -*- coding: utf-8 -*-
"""工具轮结论写回兜底（L2 findings enforce，role_runner.py v3.87）回归测试。

触发条件：本轮执行了工具（tool_results 非空）且最终正文不含锚点
`### 本轮关键结论` → 注入系统提示补写一轮（不带工具），把关键结论写进正文。
"""
import asyncio
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "guards": {"max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "roles": {"main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"}},
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


class _ToolThenTextLLM:
    """第1轮工具调用（file_read），第2轮收尾正文。anchor_at=2 时第2轮已含锚点。"""

    def __init__(self, anchor_at: int = 3):
        self.calls = 0
        self.received_tools: list = []
        self.anchor_at = anchor_at

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        self.received_tools.append(tools)
        if self.calls == 1:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c1", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
        elif self.calls == 2:
            if self.anchor_at == 2:
                yield ("text", "已读取。\n\n### 本轮关键结论\n- 读取了 x.py")
            else:
                yield ("text", "文件已读取。")
        else:
            yield ("text", "文件已读取。\n\n### 本轮关键结论\n- 读取了 x.py\n- 结论：文件存在")
        yield ("usage", {
            "prompt_tokens": 10, "completion_tokens": 5,
            "reasoning_tokens": 0, "total_tokens": 15,
        })


class _PureTextLLM:
    """纯正文、不调用工具的 LLM（验证无工具轮不触发补写）。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        yield ("text", "好的，明白了。")
        yield ("usage", {
            "prompt_tokens": 10, "completion_tokens": 5,
            "reasoning_tokens": 0, "total_tokens": 15,
        })


def _env(tmp, llm):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG,
        conv_id="c-findings", user_message="读一下 x.py", workspace=tmp,
    )
    state = PipelineState(conv_id="c-findings")
    return state, ctx, ws


_TOOLS = [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}]


@pytest.mark.asyncio
async def test_tool_executed_with_anchor_no_retry(tmp_path):
    """收尾正文已含锚点 → 不触发补写（只调用 2 轮）。"""
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    (tmp_path / "x.py").write_text("print('hi')\n", encoding="utf-8")
    llm = _ToolThenTextLLM(anchor_at=2)
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "读一下 x.py"}], _TOOLS)
    assert llm.calls == 2, f"已含锚点不应补写，实际调用 {llm.calls} 次"
    assert "### 本轮关键结论" in (result.get("text") or "")


@pytest.mark.asyncio
async def test_no_tools_no_trigger(tmp_path):
    """无工具执行的纯沟通轮不触发补写。"""
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _PureTextLLM()
    state, ctx, ws = _env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "你好"}], _TOOLS)
    assert llm.calls == 1, f"无工具执行不应补写，实际调用 {llm.calls} 次"
    assert result.get("text") == "好的，明白了。"


def test_extract_assistant_tail_picks_latest_text():
    """L3 降级保留：从待压缩段提取最近一条纯文本 assistant 正文尾部。"""
    from backend.orchestration.role_runner import _extract_assistant_tail

    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "content": "工具结果：x.py 内容"},
        {"role": "assistant", "content": "第一版正文结论：文件存在"},
        {"role": "assistant", "content": "最终结论：x.py 共 3 行，含 1 个 print\n【附加细节】：补充说明", "reasoning_content": "内部推理不应被提取"},
    ]
    tail = _extract_assistant_tail(msgs)
    assert tail == "最终结论：x.py 共 3 行，含 1 个 print\n【附加细节】：补充说明"
    assert "内部推理" not in tail, "不得从 reasoning 提取"


def test_extract_assistant_tail_empty_when_all_tool_rounds():
    """全部为工具轮 → 提取为空（仅降级提示，不虚构正文）。"""
    from backend.orchestration.role_runner import _extract_assistant_tail

    msgs = [
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "content": "工具结果：x"},
    ]
    assert _extract_assistant_tail(msgs) == ""


def test_split_compact_keeps_tail_rounds():
    """_split_messages_for_compact：middle 只含旧工具轮，tail 保留最近 keep_rounds。"""
    from backend.orchestration.role_runner import _split_messages_for_compact

    msgs = [
        {"role": "system", "content": "前缀"},
        {"role": "user", "content": "任务"},
        {"role": "assistant", "content": "旧轮1", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "content": "结果1"},
        {"role": "assistant", "content": "旧轮2", "tool_calls": [{"id": "c2"}]},
        {"role": "tool", "content": "结果2"},
        {"role": "assistant", "content": "最近轮", "tool_calls": [{"id": "c3"}]},
        {"role": "tool", "content": "结果3"},
    ]
    prefix, middle, tail = _split_messages_for_compact(msgs, keep_rounds=1)
    assert prefix == msgs[:2]
    assert len(tail) == 2 and tail[0]["tool_calls"][0]["id"] == "c3", "tail 应保留最近 1 个完整工具轮"
    assert len(middle) == 4, "middle 应为待压缩的 2 个旧工具轮"
