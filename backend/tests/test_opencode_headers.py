"""opencode 网关请求头：UA 标识与 x-opencode-session 会话标识。"""

import asyncio
import json
import os

import httpx

import backend.llm.client as client_mod
from backend.llm.client import (
    CLIENT_USER_AGENT,
    DEFAULT_OPENCODE_SESSION,
    LLMManager,
    OPENCODE_SESSION_HEADER,
    is_opencode_endpoint,
    session_context,
    session_headers,
    set_session_context,
)

GO_URL = "https://opencode.ai/zen/go/v1"
DS_URL = "https://api.deepseek.com/v1"


def _transport(seen: dict) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = dict(request.headers)
        seen["url"] = str(request.url)
        try:
            seen["body"] = json.loads(request.content.decode() or "{}")
        except (ValueError, UnicodeDecodeError):
            seen["body"] = {}
        chunk = {
            "id": "1",
            "object": "chat.completion.chunk",
            "created": 0,
            "model": "deepseek-v4-flash",
            "choices": [{"index": 0, "delta": {"content": "hi"}, "finish_reason": None}],
        }
        body = f"data: {json.dumps(chunk)}\n\ndata: [DONE]\n\n"
        return httpx.Response(
            200, content=body.encode(), headers={"content-type": "text/event-stream"}
        )

    return httpx.MockTransport(handler)


def _patch_transport(monkeypatch, seen: dict) -> None:
    orig = client_mod._make_client

    def fake(api_key: str, base_url: str, http_client=None):
        if http_client is None:
            http_client = httpx.AsyncClient(transport=_transport(seen), timeout=30)
        return orig(api_key, base_url, http_client=http_client)

    monkeypatch.setattr(client_mod, "_make_client", fake)


async def _stream(lm, base_url: str, session_id: str, calls: int = 1, tools: list | None = None) -> None:
    for _ in range(calls):
        async for _evt in lm.stream_chat_with_tools(
            messages=[{"role": "user", "content": "hi"}],
            tools=list(tools or []),
            model="deepseek-v4-flash",
            api_key="k-test",
            base_url=base_url,
            session_id=session_id,
        ):
            pass


def test_opencode_endpoint_headers_on_wire(monkeypatch):
    seen = {}
    _patch_transport(monkeypatch, seen)
    asyncio.run(_stream(LLMManager(), GO_URL, "conv-abc"))
    assert seen["headers"]["user-agent"] == CLIENT_USER_AGENT
    assert seen["headers"][OPENCODE_SESSION_HEADER] == "conv-abc"
    assert seen["url"] == GO_URL + "/chat/completions"


def test_non_opencode_endpoint_keeps_ua_without_session(monkeypatch):
    seen = {}
    _patch_transport(monkeypatch, seen)
    asyncio.run(_stream(LLMManager(), DS_URL, "conv-abc"))
    assert seen["headers"]["user-agent"] == CLIENT_USER_AGENT
    assert OPENCODE_SESSION_HEADER not in seen["headers"]


def test_empty_tools_field_omitted_on_wire(monkeypatch):
    """tools=[] 不进请求体（opencode 上游 400：`tools` must not be an empty array）。"""
    seen = {}
    _patch_transport(monkeypatch, seen)
    asyncio.run(_stream(LLMManager(), GO_URL, "conv-abc"))
    assert "tools" not in seen["body"]
    assert seen["body"]["model"] == "deepseek-v4-flash"

    one = [{
        "type": "function",
        "function": {"name": "get_time", "description": "", "parameters": {"type": "object", "properties": {}}},
    }]
    seen2 = {}
    _patch_transport(monkeypatch, seen2)
    asyncio.run(_stream(LLMManager(), GO_URL, "conv-abc", tools=one))
    assert seen2["body"]["tools"] == one



def test_session_header_stability_and_absence(monkeypatch):
    seen = {}
    _patch_transport(monkeypatch, seen)
    lm = LLMManager()
    asyncio.run(_stream(lm, GO_URL, "conv-abc", calls=2))
    assert seen["headers"][OPENCODE_SESSION_HEADER] == "conv-abc"
    asyncio.run(_stream(lm, GO_URL, ""))
    assert seen["headers"][OPENCODE_SESSION_HEADER] == DEFAULT_OPENCODE_SESSION
    assert seen["headers"]["user-agent"] == CLIENT_USER_AGENT

    assert is_opencode_endpoint(GO_URL) is True
    assert is_opencode_endpoint("https://opencode.ai/zen/v1") is True
    assert is_opencode_endpoint(DS_URL) is False
    assert is_opencode_endpoint("") is False
    assert session_headers(GO_URL, "conv-1") == {OPENCODE_SESSION_HEADER: "conv-1"}
    assert session_headers(DS_URL, "conv-1") == {}
    assert session_headers(GO_URL, "") == {OPENCODE_SESSION_HEADER: DEFAULT_OPENCODE_SESSION}


def test_session_context_fallback_and_priority(monkeypatch):
    """会话上下文兜底：显式 session_id > set_session_context 登记值 > 固定标识。"""
    set_session_context("")
    try:
        assert session_context() == ""
        assert session_headers(GO_URL) == {OPENCODE_SESSION_HEADER: DEFAULT_OPENCODE_SESSION}
        set_session_context("conv-fold-1")
        assert session_context() == "conv-fold-1"
        assert session_headers(GO_URL) == {OPENCODE_SESSION_HEADER: "conv-fold-1"}
        assert session_headers(GO_URL, "conv-explicit") == {OPENCODE_SESSION_HEADER: "conv-explicit"}
        assert session_headers(DS_URL) == {}
        seen = {}
        _patch_transport(monkeypatch, seen)
        asyncio.run(_stream(LLMManager(), GO_URL, ""))
        assert seen["headers"][OPENCODE_SESSION_HEADER] == "conv-fold-1"
        assert seen["headers"][OPENCODE_SESSION_HEADER] != DEFAULT_OPENCODE_SESSION
    finally:
        set_session_context("")


def test_test_connection_and_sync_models_send_ua(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    os.makedirs(str(tmp_path), exist_ok=True)
    import backend.main as main_mod

    from backend.config import get_config_file, save_config

    save_config(
        {
            "providers": [
                {
                    "id": "opencode-go",
                    "name": "OpenCode Go",
                    "builtin": True,
                    "base_url": GO_URL,
                    "api_key": "k-test",
                    "api_format": "chat_completions",
                    "models": [{"name": "deepseek-v4-flash", "label": "DeepSeek V4 Flash"}],
                }
            ],
            "roles": {"main": {"provider_id": "opencode-go", "model": "deepseek-v4-flash"}},
        }
    )
    assert os.path.exists(get_config_file())

    captured = {}

    class _FakeClient:
        def __init__(self, **kwargs):
            captured.update(kwargs)
            self.chat = type("_C", (), {"completions": type("_K", (), {"create": self._create})()})()
            self.responses = type("_R", (), {"create": self._create})()

        async def _create(self, **kwargs):
            return type("_Resp", (), {"choices": [], "output_text": ""})()

    import openai

    monkeypatch.setattr(openai, "AsyncOpenAI", _FakeClient)
    set_session_context("")
    res = asyncio.run(
        main_mod.api_provider_test(
            {"id": "opencode-go", "model": "deepseek-v4-flash", "api_key": "k-test"}
        )
    )
    assert res == {"ok": True}
    assert captured["default_headers"] == {
        "User-Agent": CLIENT_USER_AGENT,
        OPENCODE_SESSION_HEADER: DEFAULT_OPENCODE_SESSION,
    }

    sync_captured = {}

    class _FakeHttpxClient:
        def __init__(self, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def get(self, url, headers=None, **kwargs):
            sync_captured["headers"] = headers
            return httpx.Response(
                200,
                json={"data": [{"id": "deepseek-v4-flash"}, {"id": "glm-5.2"}]},
                request=httpx.Request("GET", url),
            )

    monkeypatch.setattr(httpx, "AsyncClient", _FakeHttpxClient)
    sync = asyncio.run(
        main_mod.api_provider_sync_models(
            {"provider_id": "opencode-go", "base_url": GO_URL, "api_key": "k-test", "free_only": False}
        )
    )
    assert sync["ok"] is True
    assert [m["name"] for m in sync["models"]] == ["deepseek-v4-flash", "glm-5.2"]
    assert sync_captured["headers"]["User-Agent"] == CLIENT_USER_AGENT
    assert sync_captured["headers"]["Authorization"] == "Bearer k-test"
    assert OPENCODE_SESSION_HEADER not in sync_captured["headers"]
