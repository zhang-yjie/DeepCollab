"""金标集：系统优化分析 analyze_conversation——空返回自动重试与链路摘要裁剪。"""

import asyncio
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class _FakeLLM:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    async def chat_completion(self, messages, **kwargs):
        self.calls.append({"messages": messages, **kwargs})
        return self.responses.pop(0) if self.responses else ""


class _Mem:
    def get_messages(self, conv_id):
        return [{"role": "user", "content": "帮我看看这个问题", "msg_type": "normal"}]


def _patch(monkeypatch):
    import backend.evolution.analyze as an

    tmp = tempfile.mkdtemp(prefix="dc_analyze_")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", tmp)
    monkeypatch.setattr(
        an, "_main_model_credentials",
        lambda cfg: ("test-model", "k", "http://x", "chat_completions", "prov"),
    )
    monkeypatch.setattr(an, "_estimate_cost", lambda m, i, o: 0.0)
    monkeypatch.setattr(an, "_build_trace_digest", lambda conv_id: "")
    return an


def _install_llm(monkeypatch, fake):
    import backend.llm.client as client_mod

    monkeypatch.setattr(client_mod, "LLMManager", lambda: fake)


def test_analyze_retries_on_empty_then_succeeds(monkeypatch):
    an = _patch(monkeypatch)
    fake = _FakeLLM(["", json.dumps({"summary": "本次会话完成了分析", "issues": []}, ensure_ascii=False)])
    _install_llm(monkeypatch, fake)
    report, reason = asyncio.run(an.analyze_conversation("c1", _Mem()))
    assert report is not None
    assert report["summary"] == "本次会话完成了分析"
    assert reason == ""
    assert len(fake.calls) == 2
    assert fake.calls[0]["max_tokens"] == an.ANALYZE_MAX_TOKENS
    assert fake.calls[0]["reasoning_effort"] == "high"
    assert fake.calls[1]["max_tokens"] == an.ANALYZE_MAX_TOKENS * 2


def test_analyze_empty_twice_returns_reason(monkeypatch):
    an = _patch(monkeypatch)
    fake = _FakeLLM(["", ""])
    _install_llm(monkeypatch, fake)
    report, reason = asyncio.run(an.analyze_conversation("c1", _Mem()))
    assert report is None
    assert "模型输出为空" in reason
    assert len(fake.calls) == 2


def test_analyze_parse_fail_retries_then_succeeds(monkeypatch):
    an = _patch(monkeypatch)
    fake = _FakeLLM(["这不是JSON", json.dumps({"summary": "s2", "issues": []}, ensure_ascii=False)])
    _install_llm(monkeypatch, fake)
    report, reason = asyncio.run(an.analyze_conversation("c1", _Mem()))
    assert report is not None
    assert reason == ""
    assert len(fake.calls) == 2
    assert fake.calls[1]["max_tokens"] == an.ANALYZE_MAX_TOKENS * 2


def test_trace_digest_clipped(monkeypatch):
    an = _patch(monkeypatch)
    big = "链" * 9000
    monkeypatch.setattr(an, "_build_trace_digest", lambda conv_id: big)
    captured = {}

    async def chat_completion(messages, **kwargs):
        captured["user"] = messages[-1]["content"]
        return json.dumps({"summary": "s", "issues": []}, ensure_ascii=False)

    fake = _FakeLLM([])
    fake.chat_completion = chat_completion
    _install_llm(monkeypatch, fake)
    report, reason = asyncio.run(an.analyze_conversation("c1", _Mem()))
    assert report is not None
    user = captured["user"]
    assert "中部省略" in user
    assert len(user) < len(big)


def test_clip_digest_short_passthrough():
    from backend.evolution.analyze import _clip_digest

    assert _clip_digest("abc", limit=10) == "abc"
    clipped = _clip_digest("x" * 100, limit=10)
    assert len(clipped) < 30
