"""image_generate 生图能力测试（主模型链路路由 + 工具护栏 + 落盘）。"""

import asyncio
import json
import os

import httpx
import pytest

from backend.config import get_uploads_dir
from backend.config import _prune_removed_builtin_providers
from backend.core.context import get_generated_images, record_generated_image, reset_turn_state
from backend.llm.image_gen import ImageGenUnavailable, resolve_image_gen_config, resolve_image_gen_target
from backend.llm.providers import get_builtin_providers
from backend.tools.image_gen_tool import ImageGenerateTool


def _cfg(main_multimodal=None, main_gen=False, insp_gen=False, mimo_gen=False, mimo_key=""):
    def _models(with_gen):
        models = [{"name": "chat-model", "capabilities": {"image_gen": False}}]
        if with_gen:
            models.append({"name": "gen-model", "capabilities": {"image_gen": True}})
        return models

    main_role = {"provider_id": "p-main", "model": "chat-model"}
    if main_multimodal is not None:
        main_role["multimodal"] = main_multimodal
    cfg = {
        "roles": {"main": main_role, "inspector": {"provider_id": "p-insp", "model": "chat-model"}},
        "providers": [
            {"id": "p-main", "base_url": "https://main.example/v1", "api_key": "k-main", "models": _models(main_gen)},
            {"id": "p-insp", "base_url": "https://insp.example/v1", "api_key": "k-insp", "models": _models(insp_gen)},
        ],
    }
    if mimo_gen or mimo_key:
        mimo_models = [{"name": "mimo-chat", "capabilities": {"image_gen": False}}]
        if mimo_gen:
            mimo_models.append({"name": "mimo-gen", "capabilities": {"image_gen": True}})
        cfg["providers"].append({
            "id": "mimo", "base_url": "https://api.xiaomimimo.com/v1",
            "api_key": mimo_key, "models": mimo_models,
        })
    return cfg


def test_builtin_zhipu_provider():
    zhipu = next(p for p in get_builtin_providers() if p["id"] == "zhipu")
    caps = {m["name"]: m["capabilities"] for m in zhipu["models"]}
    assert "vision" not in caps["glm-5.3-flash"]
    assert caps["glm-image"]["image_gen"] is True
    cfg = {"providers": [zhipu], "roles": {}}
    _prune_removed_builtin_providers(cfg)
    assert any(p["id"] == "zhipu" for p in cfg["providers"])


def test_uploads_dir_matches_main_root():
    backend_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    assert get_uploads_dir() == os.path.join(backend_root, "data", "uploads")


def test_generated_images_context_var():
    reset_turn_state()
    assert get_generated_images() == []
    record_generated_image("uploads/c1/a.png")
    record_generated_image("uploads/c1/b.png")
    record_generated_image("uploads/c1/a.png")
    assert get_generated_images() == ["uploads/c1/a.png", "uploads/c1/b.png"]
    reset_turn_state()
    assert get_generated_images() == []


def test_route_uses_role_provider_image_gen_model():
    # 用户拍板（2026-09 第 5 轮）：生图只看当前角色所属供应商，与对话模型是否 multimodal 无关
    for mm in (True, False, None):
        base, key, model, source = resolve_image_gen_target(_cfg(main_multimodal=mm, main_gen=True, insp_gen=True))
        assert (base, key, model, source) == ("https://main.example/v1", "k-main", "gen-model", "provider:main")


def test_route_no_mimo_fallback_even_when_mimo_has_image_gen():
    with pytest.raises(ImageGenUnavailable):
        resolve_image_gen_target(_cfg(main_gen=False, mimo_gen=True, mimo_key="sk-mimo"))


def test_route_follows_session_role_override():
    cfg = {
        "roles": {"main": {"provider_id": "p-a", "model": "chat-model"}},
        "providers": [
            {"id": "p-a", "base_url": "https://a.example/v1", "api_key": "k-a",
             "models": [{"name": "chat-model", "capabilities": {"image_gen": False}}]},
            {"id": "p-b", "base_url": "https://b.example/v1", "api_key": "k-b",
             "models": [{"name": "chat-model", "capabilities": {"image_gen": True}}]},
        ],
    }
    with pytest.raises(ImageGenUnavailable):
        resolve_image_gen_target(cfg, "main", {})
    base, key, model, source = resolve_image_gen_target(cfg, "main", {"main": {"provider_id": "p-b"}})
    assert (base, key, model, source) == ("https://b.example/v1", "k-b", "chat-model", "provider:main")


def test_route_inspector_provider_never_used():
    # 用户拍板（2026-09 第 2 轮）：生图不走评审员 provider（无兜底）
    with pytest.raises(ImageGenUnavailable):
        resolve_image_gen_target(_cfg(main_multimodal=False, insp_gen=True))


def test_route_unavailable_raises():
    with pytest.raises(ImageGenUnavailable):
        resolve_image_gen_target(_cfg(main_multimodal=False))
    # 失败提示必须指向当前供应商未配生图模型（不再误报「主模型未开启多模态」）
    with pytest.raises(ImageGenUnavailable, match="未配置生图模型"):
        resolve_image_gen_target(_cfg(main_multimodal=False))
    with pytest.raises(ImageGenUnavailable) as ei:
        resolve_image_gen_target(_cfg(main_multimodal=False))
    assert "主模型未开启多模态" not in str(ei.value)


def test_route_provider_level_image_gen_config():
    cfg = _cfg(main_multimodal=False)
    cfg["providers"][0]["image_gen"] = {"model": "custom-gen"}
    base, key, model, source = resolve_image_gen_target(cfg)
    assert (base, key, model, source) == ("https://main.example/v1", "k-main", "custom-gen", "provider:main")


class _FakeResponse:
    def __init__(self, status_code=200, json_body=None, content=b"", headers=None, text=""):
        self.status_code = status_code
        self._json = json_body or {}
        self.content = content
        self.headers = headers or {}
        self.text = text

    def json(self):
        return self._json


class _FakeAsyncClient:
    post_fn = None
    get_fn = None

    def __init__(self, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        return _FakeAsyncClient.post_fn(url, json, headers)

    async def get(self, url):
        return _FakeAsyncClient.get_fn(url)


@pytest.fixture
def fake_http(monkeypatch):
    import backend.tools.image_gen_tool as mod

    monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
    return mod


@pytest.fixture
def tmp_uploads(monkeypatch, tmp_path):
    import backend.tools.image_gen_tool as mod

    monkeypatch.setattr(mod, "get_uploads_dir", lambda: str(tmp_path))
    return tmp_path


def _run_tool(cfg, conv_id="c1d0e1000000000000000000000000aa", **kwargs):
    if kwargs.pop("reset", True):
        reset_turn_state()
    return asyncio.run(ImageGenerateTool().execute(
        __config__=cfg, __conv_id__=conv_id, __workspace__="", __memory__=None, **kwargs))


@pytest.fixture
def record_spy(monkeypatch):
    import backend.tools.image_gen_tool as mod

    seen = []
    monkeypatch.setattr(mod, "record_generated_image", lambda p: seen.append(p))
    return seen


def test_tool_param_validation(fake_http, tmp_uploads):
    called = []
    _FakeAsyncClient.post_fn = lambda *a, **k: called.append(1) or _FakeResponse(500)
    r1 = _run_tool({}, prompt="  ")
    r2 = _run_tool({}, prompt="x" * 1001)
    r3 = _run_tool({}, prompt="cat", size="100x100")
    r4 = _run_tool({}, prompt="cat", size="1280x1281")
    assert not r1.success and not r2.success and not r3.success and not r4.success
    assert not called and list(tmp_uploads.iterdir()) == []


def test_tool_success_url_download(fake_http, tmp_uploads, record_spy):
    _FakeAsyncClient.post_fn = lambda url, json, headers: _FakeResponse(
        200, {"data": [{"url": "https://cdn.example/img.png"}]})
    _FakeAsyncClient.get_fn = lambda url: _FakeResponse(200, content=b"\x89PNG fake", headers={"content-type": "image/png"})
    cfg = _cfg(main_gen=True)
    r = _run_tool(cfg, prompt="a cat")
    assert r.success, r.message
    rel = r.data["path"]
    assert rel.startswith("uploads/c1d0e1000000000000000000000000aa/") and rel.endswith(".png")
    parts = rel.split("/")
    local = os.path.join(str(tmp_uploads), parts[1], parts[2])
    assert os.path.isfile(local) and os.path.getsize(local) > 0
    assert record_spy == [rel]
    assert r.data["source"] == "provider:main" and r.data["model"] == "gen-model"


def test_tool_success_b64(fake_http, tmp_uploads):
    import base64

    raw = b"jpeg-bytes"
    _FakeAsyncClient.post_fn = lambda url, json, headers: _FakeResponse(
        200, {"data": [{"b64_json": base64.b64encode(raw).decode()}]})
    cfg = _cfg(main_gen=True)
    r = _run_tool(cfg, prompt="a cat")
    assert r.success, r.message
    parts = r.data["path"].split("/")
    assert os.path.isfile(os.path.join(str(tmp_uploads), parts[1], parts[2]))


def test_tool_per_turn_limit(fake_http, tmp_uploads):
    called = []
    _FakeAsyncClient.post_fn = lambda *a, **k: called.append(1) or _FakeResponse(500)
    cfg = _cfg(main_gen=True)
    cfg["guards"] = {"image_gen_max_per_turn": 1}
    reset_turn_state()
    record_generated_image("uploads/c1d0e1000000000000000000000000aa/already.png")
    r = _run_tool(cfg, prompt="a cat", reset=False)
    assert not r.success and "上限" in r.message
    assert not called


def test_tool_api_error(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json, headers: _FakeResponse(500, text="boom")
    cfg = _cfg(main_gen=True)
    r = _run_tool(cfg, prompt="a cat")
    assert not r.success and "500" in r.message
    assert list(tmp_uploads.iterdir()) == []
    assert get_generated_images() == []


def test_tool_no_credentials(fake_http, tmp_uploads):
    called = []
    _FakeAsyncClient.post_fn = lambda *a, **k: called.append(1) or _FakeResponse(500)
    r = _run_tool(_cfg(main_multimodal=False), prompt="a cat")
    assert not r.success
    assert "未配置生图模型" in r.message
    assert not called


def test_finish_turn_persists_and_emits_images():
    from types import SimpleNamespace

    from backend.orchestration.fsm import FsmContext, _finish_turn

    reset_turn_state()
    record_generated_image("uploads/c1/x.png")

    saved = {}

    class FakeMemory:
        def add_message(self, conv_id, role, content, **kw):
            saved.update(conv=conv_id, role=role, content=content, kw=kw)

    sent = []

    class FakeWS:
        async def send_json(self, payload):
            sent.append(payload)

    state = SimpleNamespace(
        conv_id="c1", mode="solo", cost_total=0.0, tokens_by_role={},
        anchor_stats={}, plan_review_verdicts=[], deliver_review_verdicts=[],
        test_list=None, deliverables=[], _turn_t0=None,
    )
    ctx = FsmContext(websocket=FakeWS(), memory=FakeMemory(), llm_manager=None, config={}, conv_id="c1")
    asyncio.run(_finish_turn(state, ctx, {"text": "图片好了", "reasoning": ""}))
    assert saved["kw"].get("images") == ["uploads/c1/x.png"]
    done = next(p for p in sent if p.get("type") == "done")
    assert done["images"] == ["uploads/c1/x.png"]

    reset_turn_state()


def test_ensure_image_gen_defaults_fills_and_sanitizes():
    from backend.config import _ensure_image_gen_defaults

    m = {}
    _ensure_image_gen_defaults(m)
    ig = m["image_gen"]
    assert ig["source"] == "custom" and ig["mode"] == "sync" and ig["size"] == "1280x1280"
    assert ig["async"] == {"poll_interval_s": 2, "timeout_s": 180}

    m2 = {"image_gen": {
        "source": "oops", "mode": "weird", "quality": "ultra", "watermark": "yes",
        "base_url": "  https://a.example/v4  ", "async": {"poll_interval_s": "abc", "timeout_s": 0},
    }}
    _ensure_image_gen_defaults(m2)
    ig2 = m2["image_gen"]
    assert ig2["source"] == "custom" and ig2["mode"] == "sync"
    assert ig2["quality"] == "" and ig2["watermark"] is None
    assert ig2["base_url"] == "https://a.example/v4"
    assert ig2["async"]["poll_interval_s"] == 2.0 and ig2["async"]["timeout_s"] == 1.0


def test_custom_config_preferred_over_role_provider():
    cfg = _cfg(main_gen=True)
    cfg["image_gen"] = {
        "source": "custom", "provider_id": "", "base_url": "https://gen.example/v4/",
        "api_key": "k-gen", "model": "glm-image", "mode": "async", "size": "1024x1024",
        "quality": "hd", "watermark": False,
        "async": {"poll_interval_s": 1, "timeout_s": 30},
    }
    t = resolve_image_gen_config(cfg, overrides={})
    assert (t["base_url"], t["api_key"], t["model"], t["source"]) == ("https://gen.example/v4", "k-gen", "glm-image", "custom")
    assert t["mode"] == "async" and t["size"] == "1024x1024"
    assert t["quality"] == "hd" and t["watermark"] is False
    assert t["poll_interval_s"] == 1.0 and t["timeout_s"] == 30.0
    assert resolve_image_gen_target(cfg, overrides={})[0] == "https://gen.example/v4"


def test_custom_config_incomplete_falls_back_to_role_provider():
    cfg = _cfg(main_gen=True)
    cfg["image_gen"] = {"source": "custom", "base_url": "https://gen.example/v4", "api_key": "", "model": ""}
    assert resolve_image_gen_config(cfg, overrides={})["source"] == "provider:main"
    cfg["image_gen"] = {"source": "role_provider", "base_url": "https://gen.example/v4", "api_key": "k-x", "model": "glm-image"}
    assert resolve_image_gen_config(cfg, overrides={})["source"] == "provider:main"


def test_custom_config_uses_provider_key_when_blank():
    cfg = _cfg(main_gen=False)
    cfg["image_gen"] = {
        "source": "custom", "provider_id": "p-main", "base_url": "", "api_key": "",
        "model": "glm-image", "mode": "sync", "size": "1280x1280",
    }
    t = resolve_image_gen_config(cfg, overrides={})
    assert (t["base_url"], t["api_key"], t["model"], t["source"]) == ("https://main.example/v1", "k-main", "glm-image", "custom")


def _async_cfg(timeout_s=30.0, interval_s=0.0):
    cfg = _cfg(main_gen=False)
    cfg["image_gen"] = {
        "source": "custom", "provider_id": "", "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "k-gen", "model": "glm-image", "mode": "async", "size": "1280x1280",
        "quality": "", "watermark": None,
        "async": {"poll_interval_s": interval_s, "timeout_s": timeout_s},
    }
    return cfg


def test_tool_async_mode_polls_until_success(fake_http, tmp_uploads, record_spy):
    posts, polls = [], []

    _FakeAsyncClient.post_fn = lambda url, json, headers: posts.append(url) or _FakeResponse(
        200, {"id": "task-123", "task_status": "PROCESSING"})

    def _get(url):
        if url.startswith("https://cdn.example/"):
            return _FakeResponse(200, content=b"\x89PNG fake", headers={"content-type": "image/png"})
        polls.append(url)
        if len(polls) < 2:
            return _FakeResponse(200, {"task_status": "PROCESSING"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "image_result": [{"url": "https://cdn.example/a.png"}]})

    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_async_cfg(), prompt="a cat")
    assert r.success, r.message
    assert posts == ["https://open.bigmodel.cn/api/paas/v4/async/images/generations"]
    assert polls == ["https://open.bigmodel.cn/api/paas/v4/async-result/task-123"] * 2
    assert r.data["mode"] == "async" and r.data["source"] == "custom" and r.data["model"] == "glm-image"
    assert record_spy == [r.data["path"]]


def test_tool_async_timeout_returns_task_id(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json, headers: _FakeResponse(200, {"id": "task-slow"})
    _FakeAsyncClient.get_fn = lambda url: _FakeResponse(200, {"task_status": "PROCESSING"})
    r = _run_tool(_async_cfg(timeout_s=1.0, interval_s=0.2), prompt="a cat")
    assert not r.success
    assert "task_id=task-slow" in r.message and "PROCESSING" in r.message
    assert r.data["task_id"] == "task-slow" and r.data["status"] == "PROCESSING"


def test_tool_async_task_id_reuses_existing_task(fake_http, tmp_uploads, record_spy):
    posts = []
    _FakeAsyncClient.post_fn = lambda *a, **k: posts.append(1) or _FakeResponse(500)

    def _get(url):
        if url.startswith("https://cdn.example/"):
            return _FakeResponse(200, content=b"\x89PNG fake", headers={"content-type": "image/png"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "image_result": [{"url": "https://cdn.example/b.png"}]})

    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_async_cfg(), prompt="a cat", task_id="task-done")
    assert r.success, r.message
    assert posts == []
    assert record_spy == [r.data["path"]]


def test_tool_async_fail_returns_error(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json, headers: _FakeResponse(200, {"id": "task-bad"})
    _FakeAsyncClient.get_fn = lambda url: _FakeResponse(200, {"task_status": "FAIL"})
    r = _run_tool(_async_cfg(), prompt="a cat")
    assert not r.success and "task_id=task-bad" in r.message
    assert r.data["task_id"] == "task-bad"


def test_config_api_masks_and_keeps_image_gen_key(monkeypatch):
    import backend.config as cfgmod
    import backend.main as mainmod

    stored = {"image_gen": {
        "source": "custom", "provider_id": "", "base_url": "https://x.example/v4",
        "api_key": "sk-real-1234", "model": "glm-image", "mode": "sync", "size": "1280x1280",
        "quality": "", "watermark": None, "async": {"poll_interval_s": 2, "timeout_s": 180},
    }}

    monkeypatch.setattr(mainmod, "load_config", lambda: json.loads(json.dumps(stored)))
    monkeypatch.setattr(cfgmod, "save_config", lambda c: stored.clear() or stored.update(c))

    view = asyncio.run(mainmod.api_config_get())["image_gen"]
    assert view["api_key"] == "****1234"
    assert view["configured"] is True
    assert view["async"]["timeout_s"] == 180

    asyncio.run(mainmod.api_config_put({"image_gen": {"api_key": "****1234", "mode": "async", "size": "1568x1056"}}))
    ig = stored["image_gen"]
    assert ig["api_key"] == "sk-real-1234"
    assert ig["mode"] == "async" and ig["size"] == "1568x1056"

    asyncio.run(mainmod.api_config_put({"image_gen": {"api_key": "sk-new-9999", "watermark": False}}))
    assert stored["image_gen"]["api_key"] == "sk-new-9999"
    assert stored["image_gen"]["watermark"] is False
