# -*- coding: utf-8 -*-
"""第一批测试计划 #5：LLM 重试链（缺口 E13/P2；2026-10-10 窗口化改造）。

覆盖（backend/llm/client.py `_create_with_retry` / `_RetryWindow` / `_retry_delay`）：
1. 失败分类：408/429/5xx/连接类可重试；其余 4xx（认证/参数错）直接上抛不重试
2. 429 带 Retry-After → 尊重响应头（delay 取 max(退避, retry-after)，且不超剩余窗口）
3. 指数退避：2s→4s→8s…封顶 8s（±20% 抖动）；重试次数由 120s 窗口决定（无次数上限）
4. 不再切换备用 provider（2026-10-10 用户拍板）：配置多个 base_url 不同的 provider 仍只
   重试同一凭证，窗口用尽即上抛原异常
5. httpx SDK 层重试上限 1 次（控重复扣费）
6. 重试成功后返回结果；llm_retry 配置解析（retry_window_s/backoff_base_s/backoff_max_s）

单测纯机械（monkeypatch asyncio.sleep + 受控时钟），0 真实网络/API 调用。
"""

import asyncio
import sys
import os

import httpx
import openai
import pytest

BACKEND_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BACKEND_ROOT)

from backend.llm import client as client_mod  # noqa: E402
from backend.llm.client import LLMManager, _make_client  # noqa: E402


def _patch_clock(monkeypatch):
    """受控时钟 + 退避记录：asyncio.sleep 记录延迟并推进时钟（窗口按睡眠消耗）。"""
    state = {"now": 0.0, "sleeps": []}
    real = client_mod._RetryWindow
    monkeypatch.setattr(
        client_mod, "_RetryWindow",
        lambda *a, **k: real(*a[:3], clock=lambda: state["now"]),
    )

    async def _sleep(seconds):
        state["sleeps"].append(seconds)
        state["now"] += seconds
        return None

    monkeypatch.setattr(asyncio, "sleep", _sleep)
    return state


def test_retryable_status_classification():
    assert LLMManager._retryable_status(408) is True
    assert LLMManager._retryable_status(429) is True
    assert LLMManager._retryable_status(500) is True
    assert LLMManager._retryable_status(503) is True
    assert LLMManager._retryable_status(None) is True

    assert LLMManager._retryable_status(401) is False
    assert LLMManager._retryable_status(400) is False
    assert LLMManager._retryable_status(404) is False
    assert LLMManager._retryable_status(403) is False


def _api_error(status: int, message: str = "boom", headers: dict | None = None):
    req = httpx.Request("POST", "https://api.deepseek.com/v1/chat/completions")
    resp = httpx.Response(status, headers=headers or {}, request=req)
    return openai.APIStatusError(message, response=resp, body=None)


async def _run_retry(mgr, factory, base_url="https://a.example.com", api_key="sk-retry"):
    return await mgr._create_with_retry(factory, base_url=base_url, api_key=api_key)


@pytest.mark.asyncio
async def test_retry_429_respects_retry_after(monkeypatch):
    """429 带 Retry-After=5 → 每段延迟取 max(退避, 5)，窗口耗尽后上抛原异常。"""
    state = _patch_clock(monkeypatch)
    mgr = LLMManager()
    mgr.configure(retry_cfg={"retry_window_s": 20.0, "backoff_base_s": 2.0, "backoff_max_s": 4.0})
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        raise _api_error(429, "rate limited", {"retry-after": "5"})

    with pytest.raises(openai.APIStatusError):
        await _run_retry(mgr, factory)

    assert state["sleeps"][0] == 5.0, f"Retry-After=5 应覆盖退避基值，实际首段延迟 {state['sleeps'][0]}"
    assert all(4.99 <= s <= 5.01 for s in state["sleeps"]), f"每段都受 Retry-After 约束: {state['sleeps']}"
    assert all(s <= 20.0 for s in state["sleeps"])
    assert len(calls) >= 2
    assert all(c is None for c in calls), "不再切换到备用 provider"


@pytest.mark.asyncio
async def test_retry_5xx_exponential_backoff(monkeypatch):
    """5xx 连续失败 → 退避指数递增（2s→4s→8s 封顶 ±20% 抖动），窗口用尽后上抛。"""
    state = _patch_clock(monkeypatch)
    mgr = LLMManager()
    mgr.configure(retry_cfg={"retry_window_s": 30.0, "backoff_base_s": 2.0, "backoff_max_s": 8.0})
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        raise _api_error(503, "server busy")

    with pytest.raises(openai.APIStatusError):
        await _run_retry(mgr, factory)

    sleeps = state["sleeps"]
    assert 1.6 <= sleeps[0] <= 2.4, f"首段退避应为 2s（±20%），实际 {sleeps[0]}"
    assert 3.2 <= sleeps[1] <= 4.8, f"第二段应为 4s（±20%），实际 {sleeps[1]}"
    assert all(s <= 9.6 for s in sleeps[2:]), f"第三段起封顶 8s（±20%），实际 {sleeps[2:]}"
    assert 3 <= len(sleeps) <= 6, f"30s 窗口内退避段数异常: {len(sleeps)}"
    assert all(c is None for c in calls)


@pytest.mark.asyncio
async def test_retry_401_no_retry(monkeypatch):
    """401 认证错误不重试（直接上抛，避免无效重试扣费）。"""
    mgr = LLMManager()
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        raise _api_error(401, "invalid api key")

    with pytest.raises(openai.APIStatusError):
        await _run_retry(mgr, factory)

    assert len(calls) == 1, f"401 不应重试，实际 {len(calls)} 次"


@pytest.mark.asyncio
async def test_retry_success_after_transient(monkeypatch):
    """第 1 次 429 → 退避 → 第 2 次成功：返回结果，不抛错。"""
    state = _patch_clock(monkeypatch)
    mgr = LLMManager()
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        if len(calls) == 1:
            raise _api_error(429)
        return "ok"

    result = await _run_retry(mgr, factory)
    assert result == "ok" and len(calls) == 2
    assert len(state["sleeps"]) == 1


@pytest.mark.asyncio
async def test_retry_connection_error_retried(monkeypatch):
    """连接类错误（无 HTTP 状态）视为可重试：APIConnectionError → 重试。"""
    _patch_clock(monkeypatch)
    mgr = LLMManager()
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        if len(calls) == 1:
            raise openai.APIConnectionError(request=httpx.Request("POST", "https://a.example.com"))
        return "ok"

    result = await _run_retry(mgr, factory)
    assert result == "ok" and len(calls) == 2


@pytest.mark.asyncio
async def test_no_fallback_provider_switch(monkeypatch):
    """配置多个 base_url 不同的 provider → 只重试同一凭证，绝不切换备用（窗口用尽即上抛）。"""
    _patch_clock(monkeypatch)
    mgr = LLMManager()
    mgr.configure(
        providers=[
            {"id": "deepseek", "api_key": "sk-a", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"},
            {"id": "opencode-go", "api_key": "sk-b", "base_url": "https://opencode.ai/zen/go/v1", "api_format": "chat_completions"},
        ],
        retry_cfg={"retry_window_s": 5.0, "backoff_base_s": 1.0, "backoff_max_s": 1.0},
    )
    seen = []

    async def factory(creds=None):
        seen.append(creds)
        raise _api_error(503, "primary down")

    with pytest.raises(openai.APIStatusError) as ei:
        await _run_retry(mgr, factory, base_url="https://api.deepseek.com/v1", api_key="sk-a")

    assert "primary down" in str(ei.value), "应上抛主凭证异常本身"
    assert all(c is None for c in seen), "不得出现任何备用凭证调用"
    assert len(seen) >= 3, f"窗口内应重试多次，实际 {len(seen)} 次"


@pytest.mark.asyncio
async def test_retry_window_exhausted_raises_original(monkeypatch):
    """窗口耗尽后上抛原异常：总退避不超过窗口，且不无限重试。"""
    state = _patch_clock(monkeypatch)
    mgr = LLMManager()
    mgr.configure(retry_cfg={"retry_window_s": 3.0, "backoff_base_s": 1.0, "backoff_max_s": 1.0})
    calls = []

    async def factory(creds=None):
        calls.append(creds)
        raise _api_error(503, "all down")

    with pytest.raises(openai.APIStatusError) as ei:
        await _run_retry(mgr, factory)

    assert "all down" in str(ei.value)
    assert state["now"] <= 3.000001, f"总退避不得超过窗口，实际 {state['now']}"
    assert 2 <= len(calls) <= 6, f"窗口内请求次数异常: {len(calls)}"


@pytest.mark.asyncio
async def test_retry_settings_custom_and_invalid(monkeypatch):
    """llm_retry 配置解析：(窗口, 退避基值, 退避封顶)；非法值回退默认；退役键被忽略。"""
    mgr = LLMManager()
    mgr.configure(retry_cfg={"retry_window_s": 30.0, "backoff_base_s": 0.5, "backoff_max_s": 3.0})
    assert mgr._retry_settings() == (30.0, 0.5, 3.0)

    mgr.configure(retry_cfg={"retry_window_s": "abc", "backoff_base_s": None, "backoff_max_s": 1.0})
    window, base, cap = mgr._retry_settings()
    assert window == 120.0 and base == 2.0 and cap == 2.0, "非法值应回退默认且 cap>=base"

    mgr.configure(retry_cfg={"max_attempts": 2, "fallback_enabled": False})
    assert mgr._retry_settings() == (120.0, 2.0, 8.0), "退役键不再参与重试预算"


def test_httpx_max_retries_capped_at_one():
    """SDK 层自动重试上限 1 次（控重复扣费；业务层重试由 _create_with_retry 负责）。"""
    async def _check():
        client = _make_client("sk-httpxtest-1", "https://api.deepseek.com/v1")
        assert client.max_retries == 1, f"AsyncOpenAI max_retries 应为 1，实际 {client.max_retries}"

        client2 = _make_client("sk-httpxtest-1", "https://api.deepseek.com/v1")
        assert client2 is client

    asyncio.run(_check())
