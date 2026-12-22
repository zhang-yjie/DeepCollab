# -*- coding: utf-8 -*-
"""流读取阶段中断安全重试（v3.89 引入 / v3.90 加固 / v3.91 改窗口 / 2026-10-10 窗口 120s）。

覆盖 backend/llm/client.py：
- 读流中途传输层中断（httpx / httpx2 / httpcore / httpcore2 族）且未产出正文
  → 自动重建请求重试（120s 总窗口 + 指数抖动退避，约 14~20 次）；只产出思考同样可重试
- 已产出正文或工具调用后中断 → 不再重试，yield stream_error 收尾（避免重复输出）
- 连续中断耗尽 120s 窗口 → 不再重试，收尾 yield stream_error
- 异常判定含 httpx2（openai SDK 3.x 传输库）与 httpcore2 原始异常，不再裸抛
- 无中断时事件契约不变（回归）
- _RetryWindow / _retry_sleep / _retry_delay 的窗口、抖动与竞速边界（与请求建立层共用）

覆盖 backend/orchestration：
- _apply_stream_error_tail 统一提示「流输出中断，请稍后重试」
- fsm._finalize_interrupted_draft 整轮失败时把已产出思考定稿落库（interrupted）

单测纯机械（monkeypatch _create_with_retry/asyncio.sleep），0 真实网络/API 调用。
"""

import asyncio
import os
import sys
import types
from types import SimpleNamespace

import httpx
import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.llm import client as client_mod  # noqa: E402
from backend.llm.client import (  # noqa: E402
    LLMManager,
    _RETRY_WINDOW,
    _RetryWindow,
    _collect_stream_interrupt_types,
    _retry_delay,
    _retry_sleep,
    _stream_error_retryable,
    is_stream_interrupt,
)
from backend.orchestration.fsm import _finalize_interrupted_draft  # noqa: E402
from backend.orchestration.role_runner import (  # noqa: E402
    _STREAM_INTERRUPT_HINT,
    _apply_stream_error_tail,
)

try:
    import httpx2  # type: ignore # noqa: E402
except Exception:
    httpx2 = None


def _chunk(content=None, finish=None, usage=None, tool_calls=None):
    delta = SimpleNamespace(
        content=content,
        tool_calls=tool_calls,
        reasoning_content=None,
    )
    choice = SimpleNamespace(delta=delta, finish_reason=finish)
    return SimpleNamespace(choices=[choice] if choice else [], usage=usage)


def _usage_chunk(prompt=10, completion=5, total=15):
    u = SimpleNamespace(
        prompt_tokens=prompt,
        completion_tokens=completion,
        total_tokens=total,
        prompt_cache_hit_tokens=0,
        prompt_cache_miss_tokens=0,
        reasoning_tokens=0,
        completion_tokens_details=None,
    )
    return SimpleNamespace(choices=[], usage=u)


def _rbp():
    return httpx.RemoteProtocolError(
        "peer closed connection without sending complete message body "
        "(incomplete chunked read)")


class _MockStream:
    """模拟 openai AsyncStream：iter 产出 chunks，chunk 可以是 Exception（抛出）。"""

    def __init__(self, chunks):
        self._chunks = list(chunks)
        self.closed = False

    def __aiter__(self):
        return self._gen()

    async def _gen(self):
        for c in self._chunks:
            if isinstance(c, Exception):
                raise c
            yield c

    async def close(self):
        self.closed = True


async def _noop_sleep(s):
    return None


class _FakeClock:
    """可控假时钟（窗口测试用）：每次读取返回当前值并推进固定步长。"""

    def __init__(self, step: float):
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        now = self._now
        self._now += self._step
        return now


def _patch_window_clock(monkeypatch, step):
    """把 client 的窗口预算换成固定步长假时钟，让窗口耗尽可确定复现。"""
    real = client_mod._RetryWindow
    monkeypatch.setattr(
        client_mod, "_RetryWindow",
        lambda *a, **k: real(clock=_FakeClock(step)),
    )


def _install_factory(monkeypatch, plans):
    """monkeypatch _create_with_retry：按调用顺序返回 plans 中的 mock stream。"""
    mgr = LLMManager()
    calls = {"n": 0}
    streams = []

    async def fake_create(factory, **kw):
        i = calls["n"]
        calls["n"] += 1
        s = _MockStream(plans[i])
        streams.append(s)
        return s

    monkeypatch.setattr(mgr, "_create_with_retry", fake_create)
    return mgr, calls, streams


@pytest.mark.asyncio
async def test_interrupt_no_content_retries_then_success(monkeypatch):
    """未产出内容时流中断 → 自动重建请求，第二次成功：事件完整、无异常。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, streams = _install_factory(monkeypatch, [
        [_rbp()],
        [_chunk(content="你好"), _chunk(finish="stop"), _usage_chunk()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 2, "应重试 1 次（共 2 次请求）"
    assert streams[0].closed and streams[1].closed
    types = [t for t, _ in events]
    assert ("content", "你好") in events
    assert ("text", "你好") in events
    assert ("tool_calls", []) in events
    assert ("finish_reason", "stop") in events
    assert not any(t == "stream_error" for t in types), "重试成功后不应再报错"


@pytest.mark.asyncio
async def test_interrupt_on_cold_start_types_not_initialized(monkeypatch):
    """冷启动（类型集合尚未初始化）时流中断 → 正常重建请求重试，不得抛 TypeError。

    回归 2026-10-26 事故：except 子句直接引用模块常量，未初始化时为 None，
    异常发生时求值抛 TypeError，把真正的流中断顶掉、重试保护整体失效。
    """
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    monkeypatch.setattr(client_mod, "_STREAM_INTERRUPT_TYPES", None)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [_rbp()],
        [_chunk(content="ok"), _chunk(finish="stop"), _usage_chunk()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 2, "未初始化状态下流中断应被捕获并重试"
    assert ("text", "ok") in events
    assert not any(t == "stream_error" for t, _ in events)
    assert client_mod._STREAM_INTERRUPT_TYPES, "首次中断后应完成类型集合初始化"


@pytest.mark.asyncio
async def test_interrupt_after_content_no_retry(monkeypatch):
    """已产出 content 后中断 → 不再发起第二次请求，yield stream_error，text 保留。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, streams = _install_factory(monkeypatch, [
        [_chunk(content="partial"), _rbp()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 1, "已产出内容后不应重试"
    types = [t for t, _ in events]
    assert "stream_error" in types
    assert ("text", "partial") in events, "已产出部分内容应保留返回"


@pytest.mark.asyncio
async def test_interrupt_after_reasoning_retries(monkeypatch):
    """只产出思考后中断 → 允许重试（思考不进历史，重试可救回整轮；正文未出无重复输出风险）。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    delta = SimpleNamespace(content=None, tool_calls=None, reasoning_content="思考")
    rchunk = SimpleNamespace(choices=[SimpleNamespace(delta=delta, finish_reason=None)], usage=None)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [rchunk, _rbp()],
        [_chunk(content="正文"), _chunk(finish="stop"), _usage_chunk()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 2, "只产出思考后应重试一次"
    assert ("reasoning", "思考") in events
    assert ("text", "正文") in events
    assert not any(t == "stream_error" for t, _ in events), "重试成功后不应再报中断"


@pytest.mark.asyncio
async def test_interrupt_exhausts_retry_window(monkeypatch):
    """连续中断耗尽 120s 窗口（假时钟 20s 步进 = 重试 6 次）→ 不再重试，收尾 stream_error。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    _patch_window_clock(monkeypatch, 20.0)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [_rbp()] for _ in range(8)
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert _RETRY_WINDOW == 120.0
    assert calls["n"] == 7, "1 初始 + 6 重试（窗口用尽），之后不再重试"
    assert any(t == "stream_error" for t, _ in events)


@pytest.mark.asyncio
async def test_interrupt_retries_many_times_within_window(monkeypatch):
    """窗口内持续重试：假时钟 7s 步进下重试 18 次（共 19 次请求）才因窗口用尽收尾。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    _patch_window_clock(monkeypatch, 7.0)
    mgr, calls, _streams = _install_factory(monkeypatch, [[_rbp()] for _ in range(20)])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 19, "1 初始 + 18 重试（窗口 120s 内）"
    assert any(t == "stream_error" for t, _ in events)


def test_retry_delay_is_exponential_with_jitter():
    """退避为「指数封顶 × [0.8,1.2) 抖动」：区间不越界，且确实抖动（非固定值）。"""
    d1 = [_retry_delay(1) for _ in range(50)]
    d2 = [_retry_delay(2) for _ in range(50)]
    d3 = [_retry_delay(3) for _ in range(50)]
    d9 = [_retry_delay(9) for _ in range(50)]
    assert all(1.6 <= v <= 2.4 for v in d1)
    assert all(3.2 <= v <= 4.8 for v in d2)
    assert all(6.4 <= v <= 9.6 for v in d3)
    assert all(6.4 <= v <= 9.6 for v in d9), "第 4 次起封顶 8s（乘抖动后 ≤ 9.6s）"
    assert len({round(v, 6) for v in d1}) > 1, "退避缺少抖动"
    assert all(_retry_delay(2000) <= 9.6 for _ in range(10)), "极大 attempt 不因指数溢出而崩"


def test_retry_delay_capped_by_remaining_window():
    """退避不超过剩余窗口：remaining 更小时取 remaining，remaining 为 0 时退避为 0。"""
    assert all(_retry_delay(9, 0.4) <= 0.4 for _ in range(50))
    assert _retry_delay(9, 0.0) == 0.0
    assert all(v <= 9.6 for v in (_retry_delay(4, 100.0) for _ in range(50)))


def test_retry_window_spends_120s_then_stops():
    """窗口按实际退避累加消耗：重试总退避不超过 120s，用尽后拒绝，重试次数落在 12~22 次。"""
    t = {"now": 0.0}
    w = _RetryWindow(clock=lambda: t["now"])
    total = 0.0
    while True:
        allowed, delay = w.take()
        if not allowed:
            break
        t["now"] += delay
        total += delay
    assert total <= _RETRY_WINDOW, f"重试总退避越界: {total}"
    assert 12 <= w.attempt <= 22, f"120s 窗口内重试次数异常: {w.attempt}"


def test_retry_window_starts_at_first_failure():
    """窗口自首次失败起算：首次 take() 必定允许且退避在 base 区间内，耗尽后不再给预算。"""
    t = {"now": 1000.0}
    w = _RetryWindow(clock=lambda: t["now"])
    allowed, delay = w.take()
    assert allowed and 1.6 <= delay <= 2.4
    assert w.attempt == 1
    t["now"] += _RETRY_WINDOW
    assert w.take() == (False, 0.0), "窗口耗尽后不再给预算"


def test_collect_stream_interrupt_types_dynamic(monkeypatch):
    """收集按模块名动态取：注入模拟 httpx2 后其异常基类被纳入（生产 openai 3.x 场景）。"""
    mod = types.ModuleType("httpx2")

    class TransportError(Exception):
        pass

    class ReadTimeout(TransportError):
        pass

    mod.TransportError = TransportError
    mod.ReadTimeout = ReadTimeout
    monkeypatch.setitem(sys.modules, "httpx2", mod)
    collected = _collect_stream_interrupt_types(("httpx2",))
    assert TransportError in collected
    assert isinstance(ReadTimeout("simulated"), collected)


def test_httpx_and_httpcore_families_covered():
    """当前环境的 httpx / httpcore 传输异常必须命中判定（未安装的包自动跳过）。"""
    import httpcore

    assert is_stream_interrupt(httpx.ReadTimeout("x"))
    assert is_stream_interrupt(httpx.RemoteProtocolError("peer closed"))
    assert is_stream_interrupt(httpcore.ReadError("x"))
    assert not is_stream_interrupt(ValueError("not a transport error"))


@pytest.mark.skipif(httpx2 is None, reason="httpx2 未安装（开发环境 openai 2.x 走 httpx）")
def test_real_httpx2_stream_errors_covered():
    """真实 httpx2（生产 openai 3.x 传输库）读超时/协议中断必须命中流中断判定。"""
    assert is_stream_interrupt(httpx2.ReadTimeout("x"))
    assert is_stream_interrupt(httpx2.RemoteProtocolError("peer closed"))
    assert not isinstance(httpx2.ReadTimeout("x"), httpx.TransportError), (
        "前提：两套异常族互不继承——这正是原漏判根因")


@pytest.mark.asyncio
async def test_foreign_transport_exception_retried_not_raised(monkeypatch):
    """模拟 httpx2 族异常（不在 httpx 树内）→ 被流循环捕获并重试，不再裸抛到上层。"""

    class FakeHttpx2ReadTimeout(Exception):
        pass

    monkeypatch.setattr(
        client_mod, "_STREAM_INTERRUPT_TYPES",
        _collect_stream_interrupt_types() + (FakeHttpx2ReadTimeout,),
    )
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [FakeHttpx2ReadTimeout("httpx2 read timeout")],
        [_chunk(content="ok"), _chunk(finish="stop"), _usage_chunk()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 2, "外来传输异常应被捕获重试"
    assert ("text", "ok") in events
    assert not any(t == "stream_error" for t, _ in events)


@pytest.mark.asyncio
async def test_no_interrupt_contract_unchanged(monkeypatch):
    """无中断时事件契约不变：content → finish_reason → text → tool_calls → usage。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [_chunk(content="hi"), _chunk(finish="stop"), _usage_chunk()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 1
    types = [t for t, _ in events]
    assert types == ["content", "finish_reason", "text", "tool_calls", "usage"], (
        f"契约顺序变化: {types}")
    usage = next(v for t, v in events if t == "usage")
    assert usage["prompt_tokens"] == 10 and usage["total_tokens"] == 15


@pytest.mark.asyncio
async def test_half_tool_calls_with_stream_error(monkeypatch):
    """中断且已有部分工具调用累积 → stream_error 事件传出、半截 tool_calls 随事件返回
    （丢弃由 role_runner._run_stream 收尾处理）。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    tc = SimpleNamespace(
        index=0,
        id="call_1",
        function=SimpleNamespace(name="grep", arguments='{"pattern": "foo"'),
    )
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [_chunk(tool_calls=[tc]), _rbp()],
    ])
    events = [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="mimo-v2.5",
            api_key="k",
            base_url="https://api.xiaomimimo.com/v1",
        )
    ]
    assert calls["n"] == 1
    assert any(t == "stream_error" for t, _ in events)
    tcs = next(v for t, v in events if t == "tool_calls")
    assert len(tcs) == 1 and tcs[0]["function"]["name"] == "grep"


@pytest.mark.asyncio
async def test_retry_sleep_cancel_fast_exit(monkeypatch):
    """cancel_event 已置位时 _retry_sleep 立即返回 False（不等退避）。"""
    ev = asyncio.Event()
    ev.set()

    async def _forever(s):
        await asyncio.Event().wait()

    monkeypatch.setattr(asyncio, "sleep", _forever)
    assert await _retry_sleep(ev, 2.0) is False


@pytest.mark.asyncio
async def test_retry_sleep_normal(monkeypatch):
    """cancel_event 未置位时 _retry_sleep 正常等待并返回 True。"""
    ev = asyncio.Event()
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    assert await _retry_sleep(ev, 0.01) is True


def test_apply_stream_error_tail_drops_tool_calls_and_appends_hint():
    """流中断收尾：半截 tool_calls 被丢弃，正文保留并追加统一提示。"""
    tcs = [{"id": "call_1", "function": {"name": "grep", "arguments": '{"p": "x"'}}]
    text, out = _apply_stream_error_tail("部分正文", tcs, "peer closed")
    assert out == []
    assert text.startswith("部分正文")
    assert text.rstrip().endswith(_STREAM_INTERRUPT_HINT)


def test_apply_stream_error_tail_empty_text_fallback():
    """流中断收尾：text 为空 → 只给统一提示语（非空，避免空消息）。"""
    text, out = _apply_stream_error_tail("", [{"id": "call_2"}], "peer closed")
    assert out == []
    assert text == _STREAM_INTERRUPT_HINT


def test_apply_stream_error_tail_idempotent():
    """同一条消息重复收尾不叠加提示。"""
    once, _ = _apply_stream_error_tail("", [], "x")
    twice, _ = _apply_stream_error_tail(once, [], "x")
    assert twice == once


def test_finalize_interrupted_draft_keeps_reasoning(monkeypatch):
    """整轮失败：草稿思考定稿为 interrupted，正文为空时用失败提示兜底（思考不丢）。"""
    from backend.orchestration import draft_registry

    monkeypatch.setattr(draft_registry, "_MEMORY", None)
    seen: dict = {}

    class _Mem:
        def finalize_draft_message(self, mid, content, reasoning_content="", msg_type="normal"):
            seen.update(mid=mid, content=content, reasoning=reasoning_content, msg_type=msg_type)
            return True

        def add_message(self, *a, **kw):
            seen.update(add=a, addkw=kw)

    ctx = SimpleNamespace(conv_id="conv-int-1", memory=_Mem())
    draft_registry.register("conv-int-1", lambda: ("", "思考内容"), speaker="main")
    draft_registry.get_entry("conv-int-1")["msg_id"] = 42
    _finalize_interrupted_draft(ctx, "main", {"error": _STREAM_INTERRUPT_HINT})
    assert seen["mid"] == 42
    assert seen["content"] == _STREAM_INTERRUPT_HINT
    assert seen["reasoning"] == "思考内容"
    assert seen["msg_type"] == "interrupted"
    assert draft_registry.get_entry("conv-int-1") is None, "定稿后应注销草稿"


def test_finalize_interrupted_draft_prefers_draft_text(monkeypatch):
    """草稿有半截正文 → 正文优先，失败提示不覆盖已有内容。"""
    from backend.orchestration import draft_registry

    monkeypatch.setattr(draft_registry, "_MEMORY", None)
    seen: dict = {}

    class _Mem:
        def finalize_draft_message(self, mid, content, reasoning_content="", msg_type="normal"):
            seen.update(mid=mid, content=content, reasoning=reasoning_content, msg_type=msg_type)
            return True

        def add_message(self, *a, **kw):
            seen.update(add=a)

    ctx = SimpleNamespace(conv_id="conv-int-2", memory=_Mem())
    draft_registry.register("conv-int-2", lambda: ("半截正文", "思考"), speaker="main")
    draft_registry.get_entry("conv-int-2")["msg_id"] = 7
    _finalize_interrupted_draft(ctx, "main", {"error": _STREAM_INTERRUPT_HINT})
    assert seen["content"] == "半截正文"
    assert seen["reasoning"] == "思考"
    assert seen["msg_type"] == "interrupted"


def test_finalize_interrupted_draft_falls_back_to_add_message(monkeypatch):
    """无草稿但存在失败提示 → 落一条 interrupted 消息，保证历史有记录。"""
    from backend.orchestration import draft_registry

    monkeypatch.setattr(draft_registry, "_MEMORY", None)
    seen: dict = {}

    class _Mem:
        def finalize_draft_message(self, *a, **kw):
            seen.update(finalize=True)
            return True

        def add_message(self, conv_id, role, content, msg_type="normal", source="direct",
                        speaker="", reasoning_content="", **kw):
            seen.update(conv_id=conv_id, role=role, content=content,
                        msg_type=msg_type, reasoning=reasoning_content)

    ctx = SimpleNamespace(conv_id="conv-int-3", memory=_Mem())
    draft_registry.unregister("conv-int-3")
    _finalize_interrupted_draft(ctx, "main", {"error": _STREAM_INTERRUPT_HINT})
    assert seen.get("conv_id") == "conv-int-3"
    assert seen.get("content") == _STREAM_INTERRUPT_HINT
    assert seen.get("msg_type") == "interrupted"
    assert "finalize" not in seen


def _anthropic_text_stream(text: str = "你好"):
    return [
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
        {"type": "message_stop"},
    ]


def _anthropic_error_stream(message: str):
    return [{"type": "error", "message": message}]


async def _anthropic_events(mgr):
    return [
        ev async for ev in mgr.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=[],
            model="claude-sonnet-4-5",
            api_key="k",
            base_url="https://api.anthropic.com",
            api_format="anthropic",
        )
    ]


def test_stream_error_retryable_classification():
    """流内 error 可重试判定：限流/过载/5xx 命中，参数与鉴权类不命中（数字边界不误判）。"""
    assert _stream_error_retryable("rate_limit_error 429 This request would exceed ... tpm_limit")
    assert _stream_error_retryable("overloaded_error 529 overloaded")
    assert _stream_error_retryable("api_error 500 internal server error")
    assert not _stream_error_retryable(
        "invalid_request_error prompt is too long: 250000 tokens > 200000 maximum")
    assert not _stream_error_retryable("authentication_error invalid api key")


@pytest.mark.asyncio
async def test_anthropic_stream_error_rate_limit_no_body_retries(monkeypatch):
    """anthropic 流内 SSE error（429 限流）且未产出正文 → 重建请求重试，第二次成功。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    err = ("rate_limit_error 429 {\"type\":\"error\",\"error\":{\"type\":\"rate_limit_error\","
           "\"message\":\"This request would exceed the rate limit ... tpm_limit\"}}")
    mgr, calls, streams = _install_factory(monkeypatch, [
        _anthropic_error_stream(err),
        _anthropic_text_stream(),
    ])
    events = await _anthropic_events(mgr)
    assert calls["n"] == 2, "流内 429 error 且未产出正文应重建请求重试"
    assert streams[0].closed and streams[1].closed
    assert ("content", "你好") in events
    assert ("text", "你好") in events
    assert not any(t == "stream_error" for t, _ in events), "重试成功后不应再报错"


@pytest.mark.asyncio
async def test_anthropic_stream_error_after_body_no_retry(monkeypatch):
    """已产出正文后收到流内 error → 不重试（避免重复输出），照常 yield stream_error 收尾。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "半截正文"}},
            {"type": "error", "message": "rate_limit_error 429 too many requests"},
        ],
    ])
    events = await _anthropic_events(mgr)
    assert calls["n"] == 1, "已产出正文后不应重试"
    assert ("text", "半截正文") in events
    assert any(t == "stream_error" for t, _ in events)


@pytest.mark.asyncio
async def test_anthropic_stream_error_non_retryable_no_retry(monkeypatch):
    """流内 error 非瞬时错误（参数/上下文类）→ 不重试，照常 stream_error 收尾。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    mgr, calls, _streams = _install_factory(monkeypatch, [
        [{"type": "error", "message": "invalid_request_error prompt is too long: 250000 tokens > 200000 maximum"}],
    ])
    events = await _anthropic_events(mgr)
    assert calls["n"] == 1, "非瞬时错误不应重试"
    assert any(t == "stream_error" for t, _ in events)


@pytest.mark.asyncio
async def test_anthropic_stream_error_retry_window_exhausted_reports(monkeypatch):
    """连续流内 429 耗尽 120s 窗口 → 停止重试并 yield stream_error（收尾交 role_runner 提示）。"""
    monkeypatch.setattr(asyncio, "sleep", _noop_sleep)
    _patch_window_clock(monkeypatch, 30.0)
    mgr, calls, _streams = _install_factory(
        monkeypatch, [_anthropic_error_stream("rate_limit_error 429") for _ in range(20)])
    events = await _anthropic_events(mgr)
    assert calls["n"] > 1, "应先重试再放弃"
    assert any(t == "stream_error" for t, _ in events), "窗口耗尽后 stream_error 必须传出"
