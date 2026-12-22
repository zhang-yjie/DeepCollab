# -*- coding: utf-8 -*-
"""内容退化检测回归（v3.9x）：低质重复输出中断 + 系统提示重试。

判据（尾部 3000 字符窗口，双条件同时成立）：
- 压缩比（zlib）≤ 0.08
- 滑窗去重率（64 字符滑窗、步长 1 的不同子串占比）≤ 0.20

阈值经本机库 458 条 3000+ 字真实正文/思考校准：真实样本滑窗去重率最低 0.727、
压缩比最低 0.338，零误杀；重复退化样本滑窗去重率 ≤ 0.023、压缩比 ≤ 0.032。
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

_LINK = "<p>https://example.com/path/to/page?utm_source=x&amp;utm_medium=y</p>"
_DEGEN = _LINK * 60
_NORMAL = "已重新组织输出：结论如下。"

_CN_SENTENCES = [
    "服务启动后先校验配置项，再加载持久化数据。",
    "若缓存未命中则回源查询，并把结果写回本地索引。",
    "任务调度器按优先级出队，超时任务转入重试队列。",
    "日志按会话切分，异常堆栈单独落盘便于回溯。",
    "接口鉴权失败时直接拒绝，不进入业务处理链路。",
    "批量写入需要开启事务，失败时整体回滚。",
    "上下文超过阈值触发压缩，保留最近的原文片段。",
    "工具执行结果统一包裹数据边界，避免指令注入。",
]


def _cn_prose() -> str:
    return "".join(_CN_SENTENCES[i % len(_CN_SENTENCES)] + f"（第 {i} 段）" for i in range(220))


def _markdown_table() -> str:
    return "".join(f"| 行{i} | 值{i * 7} | 说明第{i}项 |\n" for i in range(220))


def _json_list() -> str:
    return "[" + ",".join(
        f'{{"id": {i}, "name": "item_{i}", "ok": {i % 2 == 0}}}' for i in range(220)) + "]"


def _code() -> str:
    return "".join(
        f"def handler_{i}(payload):\n    return payload.get('k{i}', {i * 3})\n\n" for i in range(120))


def test_repeat_fragment_detected():
    from backend.orchestration.role_runner import is_degenerated_text

    assert is_degenerated_text(_LINK * 60) is True


def test_same_char_detected():
    from backend.orchestration.role_runner import is_degenerated_text

    assert is_degenerated_text("a" * 5000) is True


@pytest.mark.parametrize("text", [_cn_prose(), _markdown_table(), _json_list(), _code()],
                         ids=["cn-prose", "markdown-table", "json-list", "code"])
def test_normal_long_output_not_detected(text):
    from backend.orchestration.role_runner import is_degenerated_text

    assert is_degenerated_text(text) is False


def test_short_text_not_detected():
    from backend.orchestration.role_runner import is_degenerated_text

    assert is_degenerated_text("abc" * 100) is False


def test_switch_off_disables_detection():
    from backend.orchestration.role_runner import _degeneration_cfg, is_degenerated_text

    cfg = _degeneration_cfg(None)
    assert is_degenerated_text(_DEGEN, cfg) is True
    cfg["enabled"] = False
    assert is_degenerated_text(_DEGEN, cfg) is False


class _ScriptedLLM:
    """前 degenerate_times 次调用吐退化内容（content 或 reasoning），其后吐正常正文。"""

    def __init__(self, degenerate_times=1, channel="content", normal_text=_NORMAL):
        self.degenerate_times = degenerate_times
        self.channel = channel
        self.normal_text = normal_text
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.calls <= self.degenerate_times:
            if self.channel == "reasoning":
                yield ("reasoning_start", "")
            for i in range(0, len(_DEGEN), 250):
                await asyncio.sleep(0)
                yield ("reasoning" if self.channel == "reasoning" else "content", _DEGEN[i:i + 250])
            if self.channel == "reasoning":
                yield ("reasoning_end", "")
            yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5000, "total_tokens": 5010})
            return
        await asyncio.sleep(0)
        yield ("content", self.normal_text)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 20, "total_tokens": 30})


async def _run_turn(llm, tmp_path, conv_id="c1"):
    from backend.orchestration.fsm import FsmContext, build_role_context
    from backend.orchestration.role_runner import run_role_turn
    from backend.orchestration.state import PipelineState

    mm, _st, ws = make_env(str(tmp_path))
    ctx = FsmContext(
        websocket=ws,
        memory=mm,
        llm_manager=llm,
        config=_CFG,
        conv_id=conv_id,
        user_message="hi",
        workspace=os.path.join(tempfile.gettempdir(), "dc_degen"),
    )
    state = PipelineState(conv_id=conv_id, started_at=int(time.time()))
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(state, ctx, rc, [{"role": "user", "content": "hi"}], [])
    return result, ws


@pytest.mark.asyncio
async def test_content_degeneration_interrupts_and_retries(tmp_path):
    llm = _ScriptedLLM(degenerate_times=1, channel="content")
    result, ws = await _run_turn(llm, tmp_path)

    assert llm.calls == 2, f"未按预期重试：调用次数={llm.calls}"
    assert result.get("text") == _NORMAL
    assert any(e.get("type") == "degenerate_retry" for e in ws.sent), "未推送退化重试提示事件"
    pushed = "".join(e.get("delta") or "" for e in ws.sent if e.get("type") == "token")
    assert pushed.count(_LINK) < _DEGEN.count(_LINK), "命中后仍在推送退化内容"
    assert _LINK not in (result.get("text") or "")


@pytest.mark.asyncio
async def test_reasoning_degeneration_is_discarded(tmp_path):
    llm = _ScriptedLLM(degenerate_times=1, channel="reasoning")
    result, ws = await _run_turn(llm, tmp_path)

    assert llm.calls == 2, f"思考段退化未触发重试：调用次数={llm.calls}"
    assert result.get("text") == _NORMAL
    assert _LINK not in (result.get("reasoning") or ""), "退化思考未丢弃"


@pytest.mark.asyncio
async def test_retry_exhausted_emits_explicit_note(tmp_path):
    llm = _ScriptedLLM(degenerate_times=99, channel="content")
    result, ws = await _run_turn(llm, tmp_path)

    assert llm.calls == 3, f"重试次数应为 2：调用次数={llm.calls}"
    text = result.get("text") or ""
    assert "退化" in text, f"未给明确提示收尾：text={text[:80]}"
    assert _LINK not in text


@pytest.mark.asyncio
async def test_normal_output_single_call(tmp_path):
    llm = _ScriptedLLM(degenerate_times=0, channel="content")
    result, _ws = await _run_turn(llm, tmp_path)

    assert llm.calls == 1, "正常输出不应触发重试"
    assert result.get("text") == _NORMAL
