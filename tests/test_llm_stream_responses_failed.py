# -*- coding: utf-8 -*-
"""Responses 流 response.failed 事件处理。

上游返回 response.failed（status=failed，response.error 带 code/message）时，旧代码
只 break 出流循环并丢弃 error 详情，上层把它当「空响应」重试 2 次后提示「模型本轮
返回空响应」。修复：记录 error 到日志；未产出正文时按现有重试窗口重建请求重试；
重试预算用尽（或已产出正文）时把错误作为 stream_error 上报。
"""
import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backend.trace as trace_mod


class _Stream:
    def __init__(self, items):
        self._items = items
        self.closed = False

    def __aiter__(self):
        async def _gen():
            for item in self._items:
                yield item
        return _gen()

    async def close(self):
        self.closed = True


class _Event:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


class _Err:
    def __init__(self, code="server_error", message="boom"):
        self.code = code
        self.message = message


class _RespObj:
    def __init__(self, status="completed", incomplete_details=None, usage=None, error=None):
        self.status = status
        self.incomplete_details = incomplete_details
        self.usage = usage
        self.error = error


class _Responses:
    def __init__(self, streams):
        self._streams = list(streams)
        self.calls = 0

    async def create(self, **kwargs):
        self.calls += 1
        return self._streams.pop(0) if len(self._streams) > 1 else self._streams[0]


class _ResponsesClient:
    def __init__(self, streams):
        self.responses = _Responses(streams)


def _collect(monkeypatch, client):
    import backend.llm.client as cl

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tempfile.mkdtemp(prefix="dc_resp_failed_"))
    monkeypatch.setattr(trace_mod, "trace_enabled", lambda: False)
    monkeypatch.setattr(cl, "_make_client", lambda k, u: client)

    async def _no_sleep(cancel_event, delay):
        return True

    monkeypatch.setattr(cl, "_retry_sleep", _no_sleep)
    llm = cl.LLMManager()

    async def _run():
        out = []
        async for evt in llm.stream_chat_with_tools(
            [{"role": "user", "content": "hi"}], [], "m", "k", "http://x",
            api_format="responses",
        ):
            out.append(evt)
        return out

    return asyncio.run(_run())


def test_responses_failed_retries_then_success(monkeypatch, caplog):
    failed = _Stream([_Event("response.failed", response=_RespObj("failed", error=_Err()))])
    ok = _Stream([
        _Event("response.output_text.delta", delta="好的"),
        _Event("response.completed", response=_RespObj("completed")),
    ])
    client = _ResponsesClient([failed, ok])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, client)
    assert ("text", "好的") in evts
    assert client.responses.calls == 2, "未产出正文的 response.failed 应重建请求重试一次"
    warns = [r.getMessage() for r in caplog.records if "流式响应失败" in r.getMessage()]
    assert warns and "server_error: boom" in warns[0], "error 详情应写入日志"
    assert not any(t == "stream_error" for t, _ in evts)


def test_responses_failed_budget_exhausted_reports_stream_error(monkeypatch, caplog):
    import backend.llm.client as cl

    class _OneShot:
        attempt = 0

        def take(self):
            self.attempt += 1
            return (self.attempt <= 1, 0.0)

    monkeypatch.setattr(cl.LLMManager, "_new_retry_window", lambda self, clock=None: _OneShot())
    failed = _Stream([_Event("response.failed", response=_RespObj(
        "failed", error=_Err("rate_limit_exceeded", "slow down")))])
    client = _ResponsesClient([failed])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, client)
    errs = [v for t, v in evts if t == "stream_error"]
    assert errs and "rate_limit_exceeded: slow down" in errs[0]
    assert ("text", "") in evts
    assert client.responses.calls == 2
    assert not [r for r in caplog.records if "empty content" in r.getMessage()], \
        "response.failed 不应再被当作空响应记日志"


def test_responses_failed_after_partial_text_no_retry(monkeypatch, caplog):
    failed = _Stream([
        _Event("response.output_text.delta", delta="半截"),
        _Event("response.failed", response=_RespObj("failed", error=_Err())),
    ])
    client = _ResponsesClient([failed])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, client)
    assert ("text", "半截") in evts
    assert client.responses.calls == 1, "已产出正文后 failed 不重建请求"
    assert any(t == "stream_error" for t, _ in evts)
