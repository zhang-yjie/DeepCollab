# -*- coding: utf-8 -*-
"""额度限流（429）错误的清晰提示（2026-10-10 窗口化改造后）。

背景：原「主因优先」机制依赖备用 provider 降级链——主 429 耗尽后切备用，末位备用
（空 key）抛 Missing credentials 会把真实主因遮蔽，故最终异常附带 primary_llm_error。
2026-10-10 用户拍板「不再切换备用 provider 尝试」，降级链与 primary_llm_error 一并删除：
窗口用尽后上抛的就是主凭证异常本身，归类不再有遮蔽问题。

覆盖：
1. client._create_with_retry：429 窗口耗尽 → 上抛 429 原始异常，且不调用任何备用凭证
2. _friendly_error_text：429 归类为额度用尽/频率超限；无归类命中时回退原文

单测纯机械（monkeypatch asyncio.sleep + 受控时钟），0 真实网络/API 调用。
"""

import asyncio
import os
import sys

import httpx
import openai
import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)


def _api_error(status: int, message: str):
    req = httpx.Request("POST", "https://x.example.com/v1/chat/completions")
    resp = httpx.Response(status, request=req)
    return openai.APIStatusError(message, response=resp, body=None)


@pytest.mark.asyncio
async def test_retry_429_raises_quota_error_without_fallback(monkeypatch):
    """429 窗口耗尽 → 上抛 429 本身（不切备用），友好提示首因即额度用尽。"""
    from backend.llm import client as client_mod
    from backend.llm.client import LLMManager
    from backend.orchestration.role_runner import _friendly_error_text

    state = {"now": 0.0}
    real = client_mod._RetryWindow
    monkeypatch.setattr(
        client_mod, "_RetryWindow",
        lambda *a, **k: real(*a[:3], clock=lambda: state["now"]),
    )

    async def _sleep(seconds):
        state["now"] += seconds
        return None

    monkeypatch.setattr(asyncio, "sleep", _sleep)

    mgr = LLMManager()
    mgr.configure(
        providers=[
            {"id": "a", "api_key": "k1", "base_url": "https://a.example.com", "api_format": "chat_completions"},
            {"id": "b", "api_key": "k2", "base_url": "https://b.example.com", "api_format": "chat_completions"},
        ],
        retry_cfg={"retry_window_s": 2.0, "backoff_base_s": 1.0, "backoff_max_s": 1.0},
    )
    seen = []
    quota = _api_error(429, "Error code: 429 - Rate limit exceeded: FreeUsageLimitError")

    async def factory(creds=None):
        seen.append(creds)
        raise quota

    with pytest.raises(openai.APIStatusError) as ei:
        await mgr._create_with_retry(factory, base_url="https://a.example.com", api_key="k1")

    assert ei.value is quota, "上抛的应是主凭证的 429 原始异常"
    assert all(c is None for c in seen), "不得调用任何备用 provider 凭证"
    text = _friendly_error_text(ei.value, "subtask")
    assert text.startswith("模型额度用尽"), f"首因应为额度用尽，实际: {text}"
    assert "未配置 API Key" not in text


def test_friendly_quota_without_fallback():
    """纯 429（无备用链）→ 额度用尽提示。"""
    from backend.orchestration.role_runner import _friendly_error_text

    text = _friendly_error_text(RuntimeError("Error code: 429 - quota exceeded"), "subtask")
    assert "额度用尽" in text


def test_friendly_no_classification_unchanged():
    """无归类命中时回退行为与旧版一致。"""
    from backend.orchestration.role_runner import _friendly_error_text

    t1 = _friendly_error_text(ValueError("No API key provided."), "subtask")
    assert "未配置" in t1 and "API Key" in t1
    t2 = _friendly_error_text(RuntimeError("Error code: 401 - Invalid API key"), "subtask")
    assert "无效" in t2
    t3 = _friendly_error_text(TimeoutError("timed out"), "subtask")
    assert "超时" in t3 and "API Key" not in t3
    t4 = _friendly_error_text(RuntimeError("404 not found"), "subtask")
    assert "base_url" in t4
    raw = _friendly_error_text(RuntimeError("weird failure xyz"), "subtask")
    assert "weird failure xyz" in raw
