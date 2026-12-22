"""web_search / web_fetch DeepSeek 网页能力测试（开关、凭证回落、结果格式化、抓取回落）。"""

import asyncio
from types import SimpleNamespace

import pytest

from backend.tools.web_search_tool import WebSearchTool
from backend.tools.web_tools import WebFetchTool, resolve_deepseek_web_credentials


class _FakeResponse:
    def __init__(self, status_code=200, json_body=None, text="", headers=None, url="https://example.com/"):
        self.status_code = status_code
        self._json = json_body or {}
        self.text = text
        self.headers = headers or {}
        self.url = url

    def json(self):
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class _FakeAsyncClient:
    post_fn = None
    get_fn = None
    posts = []

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        _FakeAsyncClient.posts.append({"url": url, "json": json, "headers": headers})
        return _FakeAsyncClient.post_fn(url, json, headers)

    async def get(self, target_url):
        return _FakeAsyncClient.get_fn(target_url)


@pytest.fixture
def fake_http(monkeypatch):
    import backend.tools.web_search_tool as search_mod
    import backend.tools.web_tools as web_mod

    _FakeAsyncClient.posts = []
    _FakeAsyncClient.post_fn = None
    _FakeAsyncClient.get_fn = None
    monkeypatch.setattr(search_mod.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(web_mod.httpx, "AsyncClient", _FakeAsyncClient)
    monkeypatch.setattr(web_mod, "_dns_resolves_public", lambda url: True)
    return _FakeAsyncClient


def _cfg(enabled=False, key="", provider_key=None):
    providers = []
    if provider_key is not None:
        providers.append({
            "id": "deepseek",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": provider_key,
        })
    return {
        "web_search": {"deepseek_enabled": enabled, "deepseek_api_key": key},
        "providers": providers,
    }


def test_disabled_search_does_not_call_api(fake_http):
    fake_http.post_fn = lambda *a, **k: pytest.fail("未开启时不应发起请求")
    r = asyncio.run(WebSearchTool().execute(query="deepseek", __config__=_cfg(enabled=False)))
    assert not r.success
    assert "未开启" in r.message
    assert fake_http.posts == []


def test_enabled_without_key_reports_missing(fake_http):
    fake_http.post_fn = lambda *a, **k: pytest.fail("缺 Key 时不应发起请求")
    r = asyncio.run(WebSearchTool().execute(query="deepseek", __config__=_cfg(enabled=True)))
    assert not r.success
    assert "API Key" in r.message
    assert fake_http.posts == []


def test_credentials_prefer_dedicated_key_then_provider():
    assert resolve_deepseek_web_credentials(
        _cfg(enabled=True, key="sk-dedicated", provider_key="sk-provider")
    ) == (True, "sk-dedicated")
    assert resolve_deepseek_web_credentials(
        _cfg(enabled=True, key="", provider_key="sk-provider")
    ) == (True, "sk-provider")
    assert resolve_deepseek_web_credentials({"web_search": {"deepseek_enabled": True}}) == (True, "")
    assert resolve_deepseek_web_credentials({})[0] is False


def test_search_sends_expected_payload_and_formats_results(fake_http):
    fake_http.post_fn = lambda url, json, headers: _FakeResponse(200, json_body={"results": [
        {
            "title": "DeepSeek V4",
            "url": "https://example.com/a",
            "snippet": "短摘要",
            "summary": "长摘要" * 10,
            "rerank_score": 2.4,
            "authority": 3,
            "date": "2026-06-01T00:00:00+00:00",
            "site_name": "Example",
        },
    ]})
    r = asyncio.run(WebSearchTool().execute(
        query="deepseek v4", count=3, need_content=False, __config__=_cfg(enabled=True, key="sk-test")))
    assert r.success
    sent = fake_http.posts[0]
    assert sent["url"] == "https://api.deepseek.com/v1/tools/search"
    assert sent["json"] == {"query": "deepseek v4", "count": 3, "need_content": False}
    assert sent["headers"]["Authorization"] == "Bearer sk-test"
    text = r.data["text"]
    assert "DeepSeek V4" in text
    assert "https://example.com/a" in text
    assert "权威度 3" in text
    assert r.data["count"] == 1


def test_search_auth_and_rate_limit_errors(fake_http):
    cfg = _cfg(enabled=True, key="sk-test")
    fake_http.post_fn = lambda *a, **k: _FakeResponse(401, text="bad key")
    r = asyncio.run(WebSearchTool().execute(query="x", __config__=cfg))
    assert not r.success
    assert "鉴权失败" in r.message
    fake_http.post_fn = lambda *a, **k: _FakeResponse(429, text="")
    r2 = asyncio.run(WebSearchTool().execute(query="x", __config__=cfg))
    assert not r2.success
    assert "429" in r2.message


def test_fetch_uses_deepseek_channel_when_enabled(fake_http):
    fake_http.post_fn = lambda url, json, headers: _FakeResponse(
        200, json_body={"title": "T", "content": "# Hello"})
    fake_http.get_fn = lambda url: pytest.fail("DeepSeek 成功时不应回落本地抓取")
    r = asyncio.run(WebFetchTool().execute(
        url="https://example.com/a", format="text", __config__=_cfg(enabled=True, key="sk-test")))
    assert r.success
    assert r.data["content"] == "# Hello"
    assert r.data["source"] == "deepseek"
    assert "DeepSeek" in r.message
    assert fake_http.posts[0]["url"] == "https://api.deepseek.com/v1/tools/fetch"
    assert fake_http.posts[0]["json"] == {"url": "https://example.com/a"}


def test_fetch_falls_back_to_local_when_deepseek_fails(fake_http):
    fake_http.post_fn = lambda *a, **k: _FakeResponse(500, text="boom")
    fake_http.get_fn = lambda url: _FakeResponse(
        200, text="<html><body><p>本地正文</p></body></html>", headers={"content-type": "text/html"})
    r = asyncio.run(WebFetchTool().execute(
        url="https://example.com/a", format="text", __config__=_cfg(enabled=True, key="sk-test")))
    assert r.success
    assert "本地正文" in r.data["content"]
    assert "已回落本地抓取" in r.message


def test_fetch_skips_deepseek_when_disabled(fake_http):
    fake_http.post_fn = lambda *a, **k: pytest.fail("关闭时不应调用 DeepSeek")
    fake_http.get_fn = lambda url: _FakeResponse(
        200, text="本地正文", headers={"content-type": "text/plain"})
    r = asyncio.run(WebFetchTool().execute(
        url="https://example.com/a", format="text",
        __config__=_cfg(enabled=False, provider_key="sk-provider")))
    assert r.success
    assert r.data["content"] == "本地正文"
    assert "回落" not in r.message


def test_tool_visibility_follows_switch():
    from backend.orchestration.fsm import _tools_for_ctx

    def names(cfg):
        ctx = SimpleNamespace(config=cfg, conv_id="c1", memory=None)
        from backend.tools.base import strip_tool_prefix

        return [strip_tool_prefix(s["function"]["name"])
                for s in _tools_for_ctx(ctx, "main", solo=True)]

    assert "web_search" not in names(_cfg(enabled=False, provider_key="sk-x"))
    assert "web_search" in names(_cfg(enabled=True, provider_key="sk-x"))
