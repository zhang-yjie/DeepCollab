"""anthropic 协议（Anthropic Messages）适配层与 client 集成用例。"""

import asyncio
import json
import os

import httpx
import pytest

import backend.llm.client as client_mod
from backend.llm.anthropic import (
    AnthropicStream,
    build_payload,
    finish_reason_of,
    messages_url,
    parse_message,
    thinking_kwargs,
    to_anthropic_messages,
    to_anthropic_tools,
)
from backend.llm.client import CLIENT_USER_AGENT, LLMManager

BASE = "http://127.0.0.1:8788"


def _sse(events) -> bytes:
    parts = []
    for name, payload in events:
        parts.append(f"event: {name}\ndata: {json.dumps(payload)}\n\n")
    return "".join(parts).encode()


def _mock_http(monkeypatch, handler) -> None:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler), timeout=30)
    monkeypatch.setattr(client_mod, "_make_http_client", lambda: client)


def _evt(events, key):
    for k, v in events:
        if k == key:
            return v
    return None


def _collect_stream(agen):
    async def _run():
        return [e async for e in agen]

    return asyncio.run(_run())


def test_messages_url_variants():
    assert messages_url(BASE) == BASE + "/v1/messages"
    assert messages_url(BASE + "/") == BASE + "/v1/messages"
    assert messages_url(BASE + "/v1") == BASE + "/v1/messages"
    assert messages_url(BASE + "/v1/messages") == BASE + "/v1/messages"
    assert messages_url("https://gw.example.com/api/anthropic") == (
        "https://gw.example.com/api/anthropic/v1/messages")
    with pytest.raises(ValueError):
        messages_url("")


def test_assistant_tool_calls_and_tool_results():
    _, out = to_anthropic_messages([
        {"role": "user", "content": "跑一下"},
        {
            "role": "assistant",
            "content": "好",
            "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path": "a.txt"}'}},
                {"id": "call_2", "type": "function",
                 "function": {"name": "list_dir", "arguments": "{}"}},
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "内容A"},
        {"role": "tool", "tool_call_id": "call_2", "content": "内容B"},
    ])
    assert [m["role"] for m in out] == ["user", "assistant", "user"]
    assistant = out[1]["content"]
    assert assistant[0] == {"type": "text", "text": "好"}
    assert [b["type"] for b in assistant[1:]] == ["tool_use", "tool_use"]
    assert assistant[1]["input"] == {"path": "a.txt"}
    assert assistant[1]["name"] == "read_file"
    results = out[2]["content"]
    assert [b["type"] for b in results] == ["tool_result", "tool_result"]
    assert results[0]["tool_use_id"] == "call_1"
    assert results[1]["tool_use_id"] == "call_2"


def test_system_messages_hoisted_to_top_level():
    system, out = to_anthropic_messages([
        {"role": "system", "content": "系统1"},
        {"role": "user", "content": "hi"},
        {"role": "other_assistant", "content": "别人说的话"},
        {"role": "user", "content": "继续"},
    ])
    assert system == "系统1\n\n别人说的话"
    assert [m["role"] for m in out] == ["user"]
    assert [b["text"] for b in out[0]["content"]] == ["hi", "继续"]


def test_image_blocks_base64_and_url():
    _, out = to_anthropic_messages([
        {"role": "user", "content": "看图",
         "images": ["data:image/png;base64,AAAA", "https://x/y.jpg"]},
    ])
    blocks = out[0]["content"]
    assert blocks[0] == {"type": "text", "text": "看图"}
    assert blocks[1] == {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "AAAA"},
    }
    assert blocks[2] == {"type": "image", "source": {"type": "url", "url": "https://x/y.jpg"}}


def test_tools_schema_converted_to_input_schema():
    out = to_anthropic_tools([
        {"type": "function", "function": {
            "name": "read_file", "description": "读文件",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}}}},
        {"type": "function", "function": {"description": "无名"}},
    ])
    assert len(out) == 1
    assert out[0]["name"] == "read_file"
    assert out[0]["description"] == "读文件"
    assert out[0]["input_schema"]["properties"]["path"] == {"type": "string"}


def test_thinking_budget_clamped():
    assert thinking_kwargs("", 4000) == {}
    assert thinking_kwargs("none", 4000) == {"thinking": {"type": "disabled"}}
    assert thinking_kwargs("high", 4000) == {
        "output_config": {"effort": "high"},
        "thinking": {"type": "enabled", "budget_tokens": 3999}}
    assert thinking_kwargs("max", 100000) == {
        "output_config": {"effort": "max"},
        "thinking": {"type": "enabled", "budget_tokens": 16384}}
    assert thinking_kwargs("low", 1500) == {"output_config": {"effort": "low"}}
    payload = build_payload(
        messages=[{"role": "user", "content": "hi"}],
        model="m", max_tokens=4000, reasoning_effort="high")
    assert payload["thinking"]["budget_tokens"] == 3999
    assert payload["output_config"] == {"effort": "high"}
    off = build_payload(
        messages=[{"role": "user", "content": "hi"}],
        model="m", max_tokens=4000, reasoning_effort="none")
    assert off["thinking"] == {"type": "disabled"}
    assert "output_config" not in off
    assert "stream" not in off
    on_stream = build_payload(
        messages=[{"role": "user", "content": "hi"}],
        model="m", max_tokens=4000, stream=True)
    assert on_stream["stream"] is True


def test_parse_message_blocks_and_usage():
    text, reasoning, tool_calls, usage = parse_message({
        "content": [
            {"type": "thinking", "thinking": "推理"},
            {"type": "text", "text": "答案"},
            {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a"}},
        ],
        "stop_reason": "tool_use",
        "usage": {"input_tokens": 10, "output_tokens": 4, "cache_read_input_tokens": 6},
    })
    assert text == "答案"
    assert reasoning == "推理"
    assert tool_calls == [{
        "id": "t1", "type": "function",
        "function": {"name": "read_file", "arguments": '{"path": "a"}'},
    }]
    assert usage == {
        "prompt_tokens": 16,
        "completion_tokens": 4,
        "total_tokens": 20,
        "prompt_cache_hit_tokens": 6,
        "prompt_cache_miss_tokens": 10,
        "reasoning_tokens": 0,
    }
    assert finish_reason_of("tool_use") == "tool_calls"
    assert finish_reason_of("max_tokens") == "length"
    assert finish_reason_of("end_turn") == "stop"
    assert finish_reason_of(None) is None
    assert parse_message(None) == ("", "", [], None)


def test_anthropic_stream_parses_sse():
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", BASE + "/v1/messages"),
        content=_sse([
            ("message_start", {"type": "message_start",
                               "message": {"usage": {"input_tokens": 2}}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "你"}}),
            ("message_stop", {"type": "message_stop"}),
        ]),
        headers={"content-type": "text/event-stream"},
    )
    got = _collect_stream(AnthropicStream(resp))
    assert [e["type"] for e in got] == [
        "message_start", "content_block_delta", "message_stop"]
    assert got[1]["delta"]["text"] == "你"


def test_anthropic_stream_reports_error_event():
    resp = httpx.Response(
        200,
        request=httpx.Request("POST", BASE + "/v1/messages"),
        content=_sse([
            ("error", {"type": "error",
                       "error": {"type": "overloaded_error", "message": "busy"}}),
        ]),
        headers={"content-type": "text/event-stream"},
    )
    got = _collect_stream(AnthropicStream(resp))
    assert got[0]["type"] == "error"
    assert "overloaded_error" in got[0]["message"]


def test_chat_completion_anthropic_nonstream(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["headers"] = dict(request.headers)
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant",
            "content": [{"type": "text", "text": "pong"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 3, "output_tokens": 2},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    text = asyncio.run(lm.chat_completion(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "ping"}],
        model="m-local", api_key="k-test", base_url=BASE, api_format="anthropic",
    ))
    assert text == "pong"
    assert seen["url"] == BASE + "/v1/messages"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["headers"]["x-api-key"] == "k-test"
    assert seen["headers"]["user-agent"] == CLIENT_USER_AGENT
    assert seen["body"]["system"] == "sys"
    assert seen["body"]["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "ping"}]}]
    assert "stream" not in seen["body"]
    assert seen["body"]["model"] == "m-local"


def test_anthropic_effort_sent_in_request(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    for effort in ("low", "high", "max", "none"):
        asyncio.run(lm.chat_completion(
            [{"role": "user", "content": "hi"}], model="m-local",
            api_key="k-test", base_url=BASE, api_format="anthropic",
            reasoning_effort=effort,
        ))
    assert seen[0]["output_config"] == {"effort": "low"}
    assert seen[0]["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert seen[1]["output_config"] == {"effort": "high"}
    assert seen[1]["thinking"] == {"type": "enabled", "budget_tokens": 8192}
    assert seen[2]["output_config"] == {"effort": "max"}
    assert seen[2]["thinking"] == {"type": "enabled", "budget_tokens": 16384}
    assert seen[3]["thinking"] == {"type": "disabled"}
    assert "output_config" not in seen[3]


def test_anthropic_thinking_map_takes_priority_over_endpoint_format(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    lm.configure(providers=[{
        "id": "p-anth",
        "api_format": "anthropic",
        "models": [{"name": "m-local", "thinking_map": {
            "low": {"thinking": {"type": "enabled", "budget_tokens": 1024}},
            "high": {"thinking": {"type": "enabled", "budget_tokens": 4096}},
        }}],
    }])
    asyncio.run(lm.chat_completion(
        [{"role": "user", "content": "hi"}], model="m-local",
        api_key="k-test", base_url=BASE, api_format="anthropic",
        reasoning_effort="high", provider_id="p-anth",
    ))
    assert seen[0]["thinking"] == {"type": "enabled", "budget_tokens": 4096}
    assert "output_config" not in seen[0]


def test_anthropic_reasoning_cfg_takes_priority_over_endpoint_format(monkeypatch):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "ok"}],
            "stop_reason": "end_turn",
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    lm.configure(providers=[{
        "id": "p-anth",
        "api_format": "anthropic",
        "models": [{"name": "m-local", "reasoning": {
            "key": "thinking_budget", "options": ["low", "high"], "default": "low"}}],
    }])
    asyncio.run(lm.chat_completion(
        [{"role": "user", "content": "hi"}], model="m-local",
        api_key="k-test", base_url=BASE, api_format="anthropic",
        reasoning_effort="high", provider_id="p-anth",
    ))
    assert seen[0]["thinking_budget"] == "high"
    assert "thinking" not in seen[0]
    assert "output_config" not in seen[0]


def test_chat_with_tools_anthropic_nonstream(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(200, json={
            "content": [
                {"type": "thinking", "thinking": "想"},
                {"type": "text", "text": "ok"},
                {"type": "tool_use", "id": "t1", "name": "read_file",
                 "input": {"path": "a.txt"}},
            ],
            "stop_reason": "tool_use",
            "usage": {"input_tokens": 5, "output_tokens": 3},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    text, reasoning, tool_calls, usage = asyncio.run(lm.chat_with_tools(
        [{"role": "user", "content": "读文件"}],
        [{"type": "function", "function": {
            "name": "read_file", "description": "读文件",
            "parameters": {"type": "object", "properties": {}}}}],
        model="m-local", api_key="k-test", base_url=BASE, api_format="anthropic",
    ))
    assert text == "ok"
    assert reasoning == "想"
    assert tool_calls[0]["function"]["name"] == "read_file"
    assert tool_calls[0]["function"]["arguments"] == '{"path": "a.txt"}'
    assert usage["total_tokens"] == 8
    assert seen["body"]["tools"][0]["input_schema"] == {"type": "object", "properties": {}}


def test_stream_chat_with_tools_anthropic_events(monkeypatch):
    events = [
        ("message_start", {"type": "message_start",
                           "message": {"usage": {"input_tokens": 5, "output_tokens": 0}}}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "thinking"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "thinking_delta", "thinking": "想"}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 1,
                                 "delta": {"type": "text_delta", "text": "正文"}}),
        ("content_block_start", {"type": "content_block_start", "index": 2,
                                 "content_block": {"type": "tool_use", "id": "toolu_1",
                                                   "name": "read_file", "input": {}}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 2,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": '{"path"'}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 2,
                                 "delta": {"type": "input_json_delta",
                                           "partial_json": ': "a.txt"}'}}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "tool_use"},
                           "usage": {"output_tokens": 9}}),
        ("message_stop", {"type": "message_stop"}),
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse(events),
                              headers={"content-type": "text/event-stream"})

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    evts = _collect_stream(lm.stream_chat_with_tools(
        messages=[{"role": "user", "content": "hi"}], tools=[],
        model="m-local", api_key="k-test", base_url=BASE, api_format="anthropic"))
    kinds = [k for k, _ in evts]
    assert kinds[0:3] == ["reasoning_start", "reasoning", "reasoning_end"]
    assert _evt(evts, "content") == "正文"
    assert _evt(evts, "text") == "正文"
    assert _evt(evts, "finish_reason") == "tool_calls"
    assert _evt(evts, "truncated") is None
    tool_calls = _evt(evts, "tool_calls")
    assert tool_calls[0]["id"] == "toolu_1"
    assert tool_calls[0]["function"]["arguments"] == '{"path": "a.txt"}'
    usage = _evt(evts, "usage")
    assert usage["prompt_tokens"] == 5
    assert usage["completion_tokens"] == 9


def test_stream_chat_anthropic_skips_final_events(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=_sse([
            ("message_start", {"type": "message_start",
                               "message": {"usage": {"input_tokens": 4}}}),
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "摘要"}}),
            ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn"},
                               "usage": {"output_tokens": 2}}),
            ("message_stop", {"type": "message_stop"}),
        ]), headers={"content-type": "text/event-stream"})

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    evts = _collect_stream(lm.stream_chat(
        messages=[{"role": "system", "content": "s"}], user_message="hi",
        model="m-local", api_key="k-test", base_url=BASE, api_format="anthropic"))
    kinds = [k for k, _ in evts]
    assert "content" in kinds
    assert "usage" in kinds
    assert "finish_reason" not in kinds
    assert "tool_calls" not in kinds
    assert _evt(evts, "usage")["total_tokens"] == 6


def test_stream_error_retryable_includes_concurrent_streams():
    assert client_mod._stream_error_retryable(
        "upstream_error too many concurrent streams") is True
    assert client_mod._stream_error_retryable("upstream_error invalid request") is False


def test_stream_chat_retries_concurrent_streams_error(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(200, content=_sse([
                ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                         "delta": {"type": "thinking_delta",
                                                   "thinking": "想"}}),
                ("error", {"type": "error",
                           "error": {"type": "upstream_error",
                                     "message": "too many concurrent streams"}}),
            ]), headers={"content-type": "text/event-stream"})
        return httpx.Response(200, content=_sse([
            ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                     "delta": {"type": "text_delta", "text": "重连成功"}}),
            ("message_stop", {"type": "message_stop"}),
        ]), headers={"content-type": "text/event-stream"})

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    lm._retry_cfg = {"retry_window_s": 1.0, "backoff_base_s": 0.01,
                     "backoff_max_s": 0.02}
    evts = _collect_stream(lm.stream_chat_with_tools(
        messages=[{"role": "user", "content": "hi"}], tools=[],
        model="m-local", api_key="k-test", base_url=BASE, api_format="anthropic"))
    assert calls["n"] == 2
    assert _evt(evts, "content") == "重连成功"
    assert _evt(evts, "stream_error") is None


def test_anthropic_retry_and_no_retry_on_4xx(monkeypatch):
    calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(500, text="boom")
        return httpx.Response(200, json={
            "content": [{"type": "text", "text": "重试成功"}],
            "usage": {"input_tokens": 1, "output_tokens": 1},
        })

    _mock_http(monkeypatch, handler)
    lm = LLMManager()
    lm._retry_cfg = {"retry_window_s": 1.0, "backoff_base_s": 0.01,
                     "backoff_max_s": 0.02}
    text = asyncio.run(lm.chat_completion(
        [{"role": "user", "content": "hi"}], model="m", api_key="k",
        base_url=BASE, api_format="anthropic"))
    assert text == "重试成功"
    assert calls["n"] == 2

    seen = {"n": 0}

    def handler400(request: httpx.Request) -> httpx.Response:
        seen["n"] += 1
        return httpx.Response(400, text="bad request")

    _mock_http(monkeypatch, handler400)
    with pytest.raises(Exception) as ei:
        asyncio.run(lm.chat_completion(
            [{"role": "user", "content": "hi"}], model="m", api_key="k",
            base_url=BASE, api_format="anthropic"))
    assert "400" in str(ei.value)
    assert seen["n"] == 1


def test_provider_test_anthropic(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    os.makedirs(str(tmp_path), exist_ok=True)
    import backend.main as main_mod

    seen = {}

    class _FakeAsyncClient:
        def __init__(self, **kwargs):
            seen["init"] = kwargs

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, json=None, headers=None):
            seen["url"] = str(url)
            seen["headers"] = dict(headers or {})
            seen["body"] = json
            return httpx.Response(200, json={"content": [{"type": "text", "text": "ping"}]})

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient)
    res = asyncio.run(main_mod.api_provider_test({
        "id": "local-anthropic",
        "base_url": BASE,
        "api_key": "k-test",
        "model": "m-local",
        "api_format": "anthropic",
    }))
    assert res == {"ok": True}
    assert seen["url"] == BASE + "/v1/messages"
    assert seen["headers"]["anthropic-version"] == "2023-06-01"
    assert seen["headers"]["x-api-key"] == "k-test"
    assert seen["body"]["max_tokens"] == 1
    assert seen["body"]["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "ping"}]}]

    class _FakeAsyncClient400(_FakeAsyncClient):
        async def post(self, url, json=None, headers=None):
            return httpx.Response(400, text="invalid api key")

    monkeypatch.setattr(httpx, "AsyncClient", _FakeAsyncClient400)
    bad = asyncio.run(main_mod.api_provider_test({
        "id": "local-anthropic",
        "base_url": BASE,
        "api_key": "k-test",
        "model": "m-local",
        "api_format": "anthropic",
    }))
    assert bad["ok"] is False
    assert "400" in bad["error"]
