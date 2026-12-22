# -*- coding: utf-8 -*-
"""流式空产出诊断日志（client.py 三种协议的收尾 warning）。

场景：上游流正常结束但正文/工具调用/思考全空（usage 全 0）——旧行为没有任何日志，
无法判断是上游空响应还是流中断。修复：三处收尾打 empty content warning（含
finish/status、reasoning_chars、usage）。
"""
import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backend.trace as trace_mod


class _Delta:
    def __init__(self, content=None):
        self.content = content
        self.tool_calls = None
        self.reasoning_content = None


class _Choice:
    def __init__(self, delta=None, finish_reason=None):
        self.delta = delta
        self.finish_reason = finish_reason


class _Chunk:
    def __init__(self, choices=None, usage=None):
        self.choices = choices or []
        self.usage = usage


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


class _Completions:
    def __init__(self, stream):
        self._stream = stream

    async def create(self, **kwargs):
        return self._stream


class _Chat:
    def __init__(self, stream):
        self.completions = _Completions(stream)


class _ChatClient:
    def __init__(self, stream):
        self.chat = _Chat(stream)


class _Event:
    def __init__(self, type_, **kw):
        self.type = type_
        for k, v in kw.items():
            setattr(self, k, v)


class _RespObj:
    def __init__(self, status="completed", incomplete_details=None, usage=None):
        self.status = status
        self.incomplete_details = incomplete_details
        self.usage = usage


class _Responses:
    def __init__(self, stream):
        self._stream = stream

    async def create(self, **kwargs):
        return self._stream


class _ResponsesClient:
    def __init__(self, stream):
        self.responses = _Responses(stream)


def _collect(monkeypatch, client_factory, api_format):
    import backend.llm.client as cl

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tempfile.mkdtemp(prefix="dc_llmstream_"))
    monkeypatch.setattr(trace_mod, "trace_enabled", lambda: False)
    monkeypatch.setattr(cl, "_make_client", lambda k, u: client_factory)
    llm = cl.LLMManager()

    async def _run():
        evts = []
        async for evt in llm.stream_chat_with_tools(
            [{"role": "user", "content": "hi"}], [], "m", "k", "http://x",
            api_format=api_format,
        ):
            evts.append(evt)
        return evts

    return asyncio.run(_run())


def _empty_content_warnings(caplog):
    return [r.getMessage() for r in caplog.records if "empty content" in r.getMessage()]


def test_chat_stream_empty_logs_warning(monkeypatch, caplog):
    stream = _Stream([_Chunk(choices=[_Choice(None, "stop")])])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, _ChatClient(stream), "chat_completions")
    assert ("text", "") in evts
    warnings = _empty_content_warnings(caplog)
    assert warnings, "流式空产出应打 empty content 诊断日志"
    assert "format=chat_completions" in warnings[0]
    assert "finish=stop" in warnings[0]
    assert "tool_calls=0" in warnings[0]


def test_chat_stream_nonempty_no_warning(monkeypatch, caplog):
    stream = _Stream([
        _Chunk(choices=[_Choice(_Delta("好的"), "stop")]),
    ])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, _ChatClient(stream), "chat_completions")
    assert ("text", "好的") in evts
    assert not _empty_content_warnings(caplog), "正常产出不应打 empty content 诊断日志"


def test_responses_stream_empty_logs_warning(monkeypatch, caplog):
    stream = _Stream([_Event("response.completed", response=_RespObj("completed"))])
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        evts = _collect(monkeypatch, _ResponsesClient(stream), "responses")
    assert ("text", "") in evts
    warnings = _empty_content_warnings(caplog)
    assert warnings, "responses 流式空产出应打 empty content 诊断日志"
    assert "format=responses" in warnings[0]
    assert "status=completed" in warnings[0]
