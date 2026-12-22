"""金标集：非流式 chat_completion 空 content 诊断日志（finish_reason / 思考长度）。"""

import asyncio
import logging
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import backend.trace as trace_mod


class _Msg:
    def __init__(self, content, reasoning=None):
        self.content = content
        self.reasoning_content = reasoning


class _Choice:
    def __init__(self, msg, finish):
        self.message = msg
        self.finish_reason = finish


class _Resp:
    def __init__(self, choice):
        self.choices = [choice]


class _Completions:
    def __init__(self, resp):
        self._resp = resp

    async def create(self, **kwargs):
        return self._resp


class _Chat:
    def __init__(self, completions):
        self.completions = completions


class _Client:
    def __init__(self, resp):
        self.chat = _Chat(_Completions(resp))


def _run(monkeypatch, resp):
    import backend.llm.client as cl

    monkeypatch.setenv("SUPERGUY_DATA_DIR", tempfile.mkdtemp(prefix="dc_llmlog_"))
    monkeypatch.setattr(trace_mod, "trace_enabled", lambda: False)
    monkeypatch.setattr(cl, "_make_client", lambda k, u: _Client(resp))
    llm = cl.LLMManager()
    return asyncio.run(llm.chat_completion(
        [{"role": "user", "content": "hi"}],
        model="glm-5.3-flash",
        api_key="k",
        base_url="http://x",
        max_tokens=4000,
        reasoning_effort="none",
    ))


def test_nonstream_empty_content_logs_warning(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        out = _run(monkeypatch, _Resp(_Choice(_Msg(""), "length")))
    assert out == ""
    warnings = [r for r in caplog.records if "empty content" in r.getMessage()]
    assert warnings
    assert "length" in warnings[0].getMessage()
    assert "max_tokens=4000" in warnings[0].getMessage()


def test_nonstream_nonempty_no_warning(monkeypatch, caplog):
    with caplog.at_level(logging.WARNING, logger="backend.llm.client"):
        out = _run(monkeypatch, _Resp(_Choice(_Msg("好的"), "stop")))
    assert out == "好的"
    assert not [r for r in caplog.records if "empty content" in r.getMessage()]
