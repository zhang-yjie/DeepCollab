import asyncio
import json
import os

import pytest

from backend.core.context import get_generated_videos, record_generated_video, reset_turn_state
from backend.llm.video_gen import (
    VideoGenUnavailable,
    parse_video_gen_response,
    parse_video_gen_submit,
    resolve_video_gen_config,
    video_gen_headers,
    video_gen_payload,
    video_gen_result_endpoint,
    video_gen_submit_endpoint,
)
from backend.tools.video_gen_tool import VideoGenerateTool


CONV = "c1d0e1000000000000000000000000aa"


def _cfg(**vg_overrides):
    vg = {
        "protocol": "zhipu",
        "provider_id": "",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "api_key": "k-video",
        "access_key": "",
        "secret_key": "",
        "model": "cogvideox-3",
        "size": "1280x720",
        "duration": 5,
        "fps": 30,
        "with_audio": False,
        "quality": "",
        "async": {"poll_interval_s": 0, "timeout_s": 30},
    }
    vg.update(vg_overrides)
    return {"video_gen": vg, "providers": [], "roles": {}}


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

    async def get(self, url, headers=None):
        return _FakeAsyncClient.get_fn(url, headers)


@pytest.fixture
def fake_http(monkeypatch):
    import backend.tools.video_gen_tool as mod

    monkeypatch.setattr(mod.httpx, "AsyncClient", _FakeAsyncClient)
    return mod


@pytest.fixture
def tmp_uploads(monkeypatch, tmp_path):
    import backend.tools.video_gen_tool as mod

    monkeypatch.setattr(mod, "get_uploads_dir", lambda: str(tmp_path))
    return tmp_path


@pytest.fixture
def record_spy(monkeypatch):
    import backend.tools.video_gen_tool as mod

    seen = []
    monkeypatch.setattr(mod, "record_generated_video", lambda p: seen.append(p))
    return seen


def _run_tool(cfg, conv_id=CONV, workspace="", **kwargs):
    if kwargs.pop("reset", True):
        reset_turn_state()
    return asyncio.run(VideoGenerateTool().execute(
        __config__=cfg, __conv_id__=conv_id, __workspace__=workspace, __memory__=None, **kwargs))


def test_ensure_video_gen_defaults_fills_and_sanitizes():
    from backend.config import _ensure_video_gen_defaults

    m = {}
    _ensure_video_gen_defaults(m)
    vg = m["video_gen"]
    assert vg["size"] == "1920x1080" and vg["duration"] == 5 and vg["fps"] == 30
    assert vg["with_audio"] is False and vg["quality"] == "" and "watermark" not in vg
    assert vg["async"] == {"poll_interval_s": 5, "timeout_s": 600}

    m2 = {"video_gen": {
        "quality": "ultra", "watermark": "yes", "with_audio": "true",
        "duration": "abc", "fps": 99, "base_url": "  https://a.example/v4  ",
        "async": {"poll_interval_s": "x", "timeout_s": 0},
    }}
    _ensure_video_gen_defaults(m2)
    vg2 = m2["video_gen"]
    assert vg2["quality"] == "" and vg2["with_audio"] is False and "watermark" not in vg2
    assert vg2["duration"] == 5 and vg2["fps"] == 30
    assert vg2["base_url"] == "https://a.example/v4"
    assert vg2["async"]["poll_interval_s"] == 5.0 and vg2["async"]["timeout_s"] == 1.0

    m3 = {"video_gen": {"duration": 30}}
    _ensure_video_gen_defaults(m3)
    assert m3["video_gen"]["duration"] == 30
    m4 = {"video_gen": {"duration": 46}}
    _ensure_video_gen_defaults(m4)
    assert m4["video_gen"]["duration"] == 5


def test_resolve_video_gen_config_and_endpoints():
    t = resolve_video_gen_config(_cfg(quality="quality", duration=10, fps=60, with_audio=True))
    assert t["base_url"] == "https://open.bigmodel.cn/api/paas/v4"
    assert t["model"] == "cogvideox-3" and t["api_key"] == "k-video"
    assert t["duration"] == 10 and t["fps"] == 60 and t["with_audio"] is True
    assert t["quality"] == "quality"
    assert t["protocol"] == "zhipu"
    assert video_gen_submit_endpoint(t) == (
        "https://open.bigmodel.cn/api/paas/v4/videos/generations")
    assert video_gen_result_endpoint(t, "a b/c") == (
        "https://open.bigmodel.cn/api/paas/v4/async-result/a%20b%2Fc")
    assert resolve_video_gen_config(_cfg(size=""))["size"] == "1920x1080"


def test_resolve_falls_back_to_provider_key_and_model():
    cfg = _cfg(api_key="", model="", base_url="", provider_id="zhipu")
    cfg["providers"] = [{
        "id": "zhipu", "base_url": "https://prov.example/v4", "api_key": "k-prov",
        "models": [{"name": "cogvideox-2", "capabilities": {"video_gen": True}}],
    }]
    t = resolve_video_gen_config(cfg)
    assert t["base_url"] == "https://prov.example/v4"
    assert t["api_key"] == "k-prov" and t["model"] == "cogvideox-2"


def test_resolve_raises_when_incomplete():
    with pytest.raises(VideoGenUnavailable) as ei:
        resolve_video_gen_config({"video_gen": {"base_url": "", "api_key": "", "model": ""}})
    assert "未配置视频生成模型" in str(ei.value)


def test_payload_shapes_image_refs():
    t = resolve_video_gen_config(_cfg(quality="quality"))
    one = video_gen_payload(t, "cat", ["https://a/1.png"])
    assert one["image_url"] == "https://a/1.png"
    assert one["quality"] == "quality" and "watermark" not in one
    two = video_gen_payload(t, "cat", ["https://a/1.png", "https://a/2.png"])
    assert two["image_url"] == ["https://a/1.png", "https://a/2.png"]
    assert two["quality"] == "speed"
    plain = video_gen_payload(t, "cat", [])
    assert "image_url" not in plain


def test_tool_submits_polls_and_saves(fake_http, tmp_uploads, record_spy):
    posts, polls = [], []

    def _post(url, json_body, headers):
        posts.append((url, json_body, headers))
        return _FakeResponse(200, {"id": "task-abc", "task_status": "PROCESSING"})

    def _get(url, headers):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4-bytes", headers={"content-type": "video/mp4"})
        polls.append((url, headers))
        return _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/v.mp4"}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_cfg(), prompt="一只猫在窗台上", size="1920x1080", duration=10)
    assert r.success, r.message
    assert posts[0][0] == "https://open.bigmodel.cn/api/paas/v4/videos/generations"
    assert posts[0][1]["size"] == "1920x1080" and posts[0][1]["duration"] == 10
    assert posts[0][2] == {"Authorization": "Bearer k-video"}
    assert polls[0][0] == "https://open.bigmodel.cn/api/paas/v4/async-result/task-abc"
    assert polls[0][1] == {"Authorization": "Bearer k-video"}
    rel = r.data["path"]
    assert rel.startswith(f"uploads/{CONV}/") and rel.endswith(".mp4")
    local = os.path.join(str(tmp_uploads), rel.split("/")[1], rel.split("/")[2])
    assert os.path.isfile(local) and os.path.getsize(local) > 0
    assert record_spy == [rel]
    assert r.data["task_id"] == "task-abc" and r.data["duration"] == 10


def _stub_video_download(task_id="task-ws"):
    _FakeAsyncClient.post_fn = lambda url, json_body, headers: _FakeResponse(200, {"id": task_id})
    _FakeAsyncClient.get_fn = lambda url, headers=None: (
        _FakeResponse(200, content=b"mp4-bytes", headers={"content-type": "video/mp4"})
        if "cdn.example" in url
        else _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/v.mp4"}]})
    )


def test_tool_saves_copy_to_workspace(fake_http, tmp_uploads, record_spy, tmp_path, monkeypatch):
    import backend.core.temp_manifest as tm

    monkeypatch.setattr(tm, "get_data_dir", lambda: str(tmp_path / "data"))
    _stub_video_download()
    ws = tmp_path / "ws"
    ws.mkdir()
    r = _run_tool(_cfg(), prompt="一只猫在窗台上", workspace=str(ws))
    assert r.success, r.message
    name = os.path.basename(r.data["path"])
    saved = ws / "output" / "videos" / name
    assert saved.is_file() and saved.read_bytes() == b"mp4-bytes"
    assert r.data["workspace_path"] == str(saved)
    assert "已另存到工作区" in r.message
    assert str(saved) in tm.read_paths(CONV, kind=tm.KIND_DELIVERABLE)


def test_tool_skips_workspace_copy_without_workspace(fake_http, tmp_uploads, record_spy, tmp_path):
    _stub_video_download("task-nw")
    r = _run_tool(_cfg(), prompt="一只猫")
    assert r.success, r.message
    assert r.data["workspace_path"] == ""
    assert "已另存到工作区" not in r.message
    missing = tmp_path / "no-such-ws"
    r2 = _run_tool(_cfg(), prompt="一只猫", workspace=str(missing))
    assert r2.success and r2.data["workspace_path"] == ""
    assert not missing.exists()


def test_tool_param_guardrails(fake_http, tmp_uploads):
    called = []

    def _post(*a, **k):
        called.append(1)
        return _FakeResponse(500)

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = lambda url, headers=None: _FakeResponse(500)
    assert not _run_tool(_cfg(), prompt="  ").success
    assert not _run_tool(_cfg(), prompt="x" * 513).success
    assert not _run_tool(_cfg(), prompt="cat", size="big").success
    assert not _run_tool(_cfg(), prompt="cat", duration=7).success
    assert not _run_tool(_cfg(), prompt="cat", last_frame="uploads/x.png").success
    assert not _run_tool({"video_gen": {}}, prompt="cat").success
    assert not called
    assert list(tmp_uploads.iterdir()) == []


def test_tool_per_turn_limit(fake_http, tmp_uploads):
    called = []

    def _post(*a, **k):
        called.append(1)
        return _FakeResponse(500)

    _FakeAsyncClient.post_fn = _post
    cfg = _cfg()
    cfg["guards"] = {"video_gen_max_per_turn": 1}
    reset_turn_state()
    record_generated_video(f"uploads/{CONV}/already.mp4")
    r = _run_tool(cfg, prompt="cat", reset=False)
    assert not r.success and "上限" in r.message
    assert not called
    assert get_generated_videos() == [f"uploads/{CONV}/already.mp4"]


def test_tool_timeout_returns_task_id(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json_body, headers: _FakeResponse(200, {"id": "task-slow"})
    _FakeAsyncClient.get_fn = lambda url, headers=None: _FakeResponse(200, {"task_status": "PROCESSING"})
    cfg = _cfg()
    cfg["video_gen"]["async"] = {"poll_interval_s": 0.05, "timeout_s": 1}
    r = _run_tool(cfg, prompt="cat")
    assert not r.success
    assert "task_id=task-slow" in r.message and "PROCESSING" in r.message
    assert r.data["task_id"] == "task-slow" and r.data["status"] == "PROCESSING"


def test_tool_resume_without_resubmit(fake_http, tmp_uploads, record_spy):
    posts = []

    def _post(*a, **k):
        posts.append(1)
        return _FakeResponse(500)

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/done.mp4"}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_cfg(), prompt="", task_id="task-done")
    assert r.success, r.message
    assert posts == []
    assert record_spy == [r.data["path"]]


def test_tool_fail_status_returns_error(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json_body, headers: _FakeResponse(200, {"id": "task-bad"})
    _FakeAsyncClient.get_fn = lambda url, headers=None: _FakeResponse(200, {"task_status": "FAIL"})
    r = _run_tool(_cfg(), prompt="cat")
    assert not r.success and "task_id=task-bad" in r.message
    assert r.data["task_id"] == "task-bad"


def test_tool_rejects_non_video_download(fake_http, tmp_uploads):
    _FakeAsyncClient.post_fn = lambda url, json_body, headers: _FakeResponse(200, {"id": "t1"})

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"<html>", headers={"content-type": "text/html"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/x"}]})

    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_cfg(), prompt="cat")
    assert not r.success and "不是视频" in r.message
    assert list(tmp_uploads.iterdir()) == []


def test_tool_image_ref_from_uploads(fake_http, tmp_uploads):
    d = tmp_uploads / CONV
    d.mkdir(parents=True, exist_ok=True)
    (d / "seed.png").write_bytes(b"\x89PNG fake")
    sent = {}

    def _post(url, json_body, headers):
        sent.update(json_body)
        return _FakeResponse(200, {"id": "t2"})

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/v.mp4"}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_cfg(), prompt="让它动起来", image=f"uploads/{CONV}/seed.png")
    assert r.success, r.message
    assert sent["image_url"].startswith("data:image/png;base64,")


def test_tool_rejects_image_outside_uploads(fake_http, tmp_uploads, tmp_path):
    outside = tmp_path.parent / "secret.png"
    outside.write_bytes(b"x")
    r = _run_tool(_cfg(), prompt="cat", image=str(outside))
    assert not r.success and "越界" in r.message


def test_config_api_masks_and_keeps_video_gen_key(monkeypatch):
    import backend.config as cfgmod
    import backend.main as mainmod

    stored = {"video_gen": {
        "provider_id": "", "base_url": "https://x.example/v4", "api_key": "sk-video-1234",
        "model": "cogvideox-3", "size": "1280x720", "duration": 5, "fps": 30,
        "with_audio": False, "quality": "", "watermark": None,
        "async": {"poll_interval_s": 5, "timeout_s": 600},
    }}

    monkeypatch.setattr(mainmod, "load_config", lambda: json.loads(json.dumps(stored)))
    monkeypatch.setattr(cfgmod, "save_config", lambda c: stored.clear() or stored.update(c))

    view = asyncio.run(mainmod.api_config_get())["video_gen"]
    assert view["api_key"] == "****1234"
    assert view["configured"] is True
    assert view["async"]["timeout_s"] == 600

    asyncio.run(mainmod.api_config_put({"video_gen": {
        "api_key": "****1234", "model": "cogvideox-2", "size": "1920x1080", "duration": 10,
    }}))
    vg = stored["video_gen"]
    assert vg["api_key"] == "sk-video-1234"
    assert vg["model"] == "cogvideox-2" and vg["size"] == "1920x1080" and vg["duration"] == 10

    asyncio.run(mainmod.api_config_put({"video_gen": {"api_key": "sk-new-9999", "fps": 60, "with_audio": True}}))
    assert stored["video_gen"]["api_key"] == "sk-new-9999"
    assert stored["video_gen"]["fps"] == 60 and stored["video_gen"]["with_audio"] is True


def test_video_test_endpoint_submits_only(monkeypatch):
    import backend.config as cfgmod
    import backend.main as mainmod

    stored = {"video_gen": {
        "provider_id": "", "base_url": "https://x.example/v4", "api_key": "sk-v",
        "model": "cogvideox-3", "size": "1280x720", "duration": 5, "fps": 30,
        "with_audio": False, "quality": "", "watermark": None,
        "async": {"poll_interval_s": 5, "timeout_s": 600},
    }}
    monkeypatch.setattr(mainmod, "load_config", lambda: json.loads(json.dumps(stored)))
    seen = {}

    class _Client:
        def __init__(self, **kw):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, json=None, headers=None):
            seen["url"] = url
            seen["body"] = json
            return _FakeResponse(200, {"id": "task-test", "task_status": "PROCESSING"})

    import httpx

    monkeypatch.setattr(httpx, "AsyncClient", _Client)
    r = asyncio.run(mainmod.api_video_gen_test({"model": "cogvideox-2", "duration": 10}))
    assert r["ok"] is True and r["task_id"] == "task-test"
    assert seen["url"] == "https://x.example/v4/videos/generations"
    assert seen["body"]["model"] == "cogvideox-2" and seen["body"]["duration"] == 5

    blank = asyncio.run(mainmod.api_video_gen_test({"model": "  "}))
    assert blank["ok"] is True and seen["body"]["model"] == "cogvideox-3"

    monkeypatch.setattr(mainmod, "load_config", lambda: {"video_gen": {}})
    bad = asyncio.run(mainmod.api_video_gen_test({}))
    assert bad["ok"] is False and "未配置视频生成模型" in bad["error"]


def test_protocol_endpoints_per_provider():
    zhipu = resolve_video_gen_config(_cfg())
    assert video_gen_submit_endpoint(zhipu) == "https://open.bigmodel.cn/api/paas/v4/videos/generations"

    ark = resolve_video_gen_config(_cfg(
        protocol="ark", base_url="https://ark.example/api/v3/",
        api_key="ark-key", model="doubao-seedance-1-0-pro-250528"))
    assert ark["protocol"] == "ark"
    assert video_gen_submit_endpoint(ark) == "https://ark.example/api/v3/contents/generations/tasks"
    assert video_gen_result_endpoint(ark, "cgt-1") == "https://ark.example/api/v3/contents/generations/tasks/cgt-1"
    assert video_gen_headers(ark) == {"Authorization": "Bearer ark-key"}

    kling = resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk-1", model="kling-2.6"))
    assert kling["protocol"] == "kling" and kling["api_key"] == "kk-1"
    assert video_gen_submit_endpoint(kling) == "https://api-beijing.klingai.com/text-to-video/kling-2.6"
    assert video_gen_submit_endpoint(kling, has_image=True) == (
        "https://api-beijing.klingai.com/image-to-video/kling-2.6")
    assert video_gen_result_endpoint(kling, "t9") == "https://api-beijing.klingai.com/tasks?task_ids=t9"
    assert video_gen_headers(kling) == {"Authorization": "Bearer kk-1"}


def test_kling_requires_api_key():
    with pytest.raises(VideoGenUnavailable) as ei:
        resolve_video_gen_config(_cfg(
            protocol="kling", base_url="https://api-beijing.klingai.com",
            api_key="", access_key="ak-1", secret_key="sk-1", model="kling-2.6"))
    assert "未配置视频生成模型" in str(ei.value)


def test_ark_payload_uses_content_array():
    t = resolve_video_gen_config(_cfg(
        protocol="ark", base_url="https://ark.example/api/v3",
        api_key="ark-key", model="doubao-seedance-1-0-pro-250528",
        size="1280x720", duration=10, with_audio=True))
    text = video_gen_payload(t, "海边日落", [])
    assert text["content"] == [{"type": "text", "text": "海边日落"}]
    assert text["resolution"] == "720p" and text["ratio"] == "16:9" and text["duration"] == 10
    assert text["watermark"] is False and text["generate_audio"] is True
    assert "prompt" not in text and "size" not in text

    pair = video_gen_payload(t, "过渡", ["https://a/1.png", "https://a/2.png"])
    assert [c["type"] for c in pair["content"]] == ["text", "image_url", "image_url"]
    assert [c.get("role") for c in pair["content"][1:]] == ["first_frame", "last_frame"]
    assert pair["content"][1]["image_url"]["url"] == "https://a/1.png"

    one = video_gen_payload(t, "动起来", ["https://a/1.png"])
    assert "role" not in one["content"][1]
    assert one["content"][1]["image_url"]["url"] == "https://a/1.png"

    silent = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="ark", base_url="https://ark.example/api/v3", api_key="k", model="m")), "无声", [])
    assert "generate_audio" not in silent

    portrait = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="ark", base_url="https://ark.example/api/v3", api_key="k", model="m", size="720x1280")), "竖屏", [])
    assert portrait["ratio"] == "9:16" and portrait["resolution"] == "720p"

    hd = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="ark", base_url="https://ark.example/api/v3", api_key="k", model="m", size="1920x1080")), "高清", [])
    assert hd["resolution"] == "1080p" and hd["ratio"] == "16:9"


def test_kling_payload_shapes():
    t = resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-2.6", size="1280x720", duration=5))
    text = video_gen_payload(t, "一只猫", [])
    assert text == {"prompt": "一只猫", "settings": {
        "resolution": "720p", "aspect_ratio": "16:9", "duration": 5}}

    one = video_gen_payload(t, "动起来", ["data:image/png;base64,QUJD"])
    assert one["contents"] == [
        {"type": "prompt", "text": "动起来"},
        {"type": "first_frame", "url": "data:image/png;base64,QUJD"},
    ]
    assert one["settings"] == {"resolution": "720p", "duration": 5}
    assert "aspect_ratio" not in one["settings"]

    two = video_gen_payload(t, "过渡", ["data:image/png;base64,AAA", "https://a/last.png"])
    assert [c["type"] for c in two["contents"]] == ["prompt", "first_frame", "last_frame"]
    assert two["contents"][1]["url"] == "data:image/png;base64,AAA"
    assert two["contents"][2]["url"] == "https://a/last.png"

    hd = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-2.6", size="1920x1080", duration=10)), "长镜头", [])
    assert hd["settings"] == {"resolution": "1080p", "aspect_ratio": "16:9", "duration": 10}

    portrait = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-2.6", size="720x1280")), "竖屏", [])
    assert portrait["settings"]["aspect_ratio"] == "9:16"

    sound = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-2.6", with_audio=True)), "有声", [])
    assert sound["settings"]["audio"] == "native"

    v40 = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-4.0", size="1024x768")), "4:3", [])
    assert v40["settings"]["aspect_ratio"] == "4:3"

    v26_square = video_gen_payload(resolve_video_gen_config(_cfg(
        protocol="kling", base_url="https://api-beijing.klingai.com",
        api_key="kk", model="kling-2.6", size="1024x768")), "4:3", [])
    assert v26_square["settings"]["aspect_ratio"] == "1:1"


def test_kling_model_caps_resolution_and_duration():
    from backend.llm.video_gen import video_gen_durations_text

    def _kling(**kw):
        args = dict(protocol="kling", base_url="https://api-beijing.klingai.com", api_key="kk")
        args.update(kw)
        return resolve_video_gen_config(_cfg(**args))

    v45 = video_gen_payload(_kling(model="kling-4.5-preview", size="1280x720", duration=3), "x", [])
    assert v45["settings"]["resolution"] == "480p"
    assert v45["settings"]["duration"] == 3

    hd45 = video_gen_payload(_kling(model="kling-4.5-preview", size="1920x1080", duration=45), "x", [])
    assert hd45["settings"]["resolution"] == "1080p"
    assert hd45["settings"]["duration"] == 45

    assert _kling(model="kling-4.5-preview", duration=46)["duration"] == 5
    assert _kling(model="kling-2.6", duration=3)["duration"] == 5
    assert _kling(model="kling-2.6", duration=10)["duration"] == 10
    assert _kling(model="kling-4.0", duration=30)["duration"] == 30
    assert _kling(model="kling-4.0", duration=31)["duration"] == 5
    assert _kling(model="kling-3.0", duration=16)["duration"] == 5
    assert _kling(model="kling-3.0-turbo", duration=15)["duration"] == 15
    assert _kling(model="kling-video-o1", duration=10)["duration"] == 10

    flash = video_gen_payload(_kling(model="kling-4.0-flash", size="1920x1080"), "x", [])
    assert flash["settings"]["resolution"] == "720p"
    assert _kling(model="kling-4.0-flash", duration=21)["duration"] == 5

    assert video_gen_durations_text("kling", "kling-2.6") == "5 / 10 秒"
    assert video_gen_durations_text("kling", "kling-4.5-preview") == "3~45 秒"
    assert video_gen_durations_text("zhipu", "cogvideox-3") == "5 / 10 秒"


def test_parse_video_gen_response_per_protocol():
    zhipu_ok = parse_video_gen_response(
        "zhipu", {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn/z.mp4"}]})
    assert zhipu_ok == {"state": "success", "status": "SUCCESS", "url": "https://cdn/z.mp4"}
    assert parse_video_gen_response("zhipu", {"task_status": "PROCESSING"})["state"] == "pending"
    assert parse_video_gen_response("zhipu", {"task_status": "FAIL"})["state"] == "failed"

    ark_ok = parse_video_gen_response(
        "ark", {"status": "succeeded", "content": {"video_url": "https://cdn/a.mp4"}})
    assert ark_ok["state"] == "success" and ark_ok["url"] == "https://cdn/a.mp4"
    assert parse_video_gen_response("ark", {"status": "running"})["state"] == "pending"
    ark_bad = parse_video_gen_response(
        "ark", {"status": "failed", "error": {"code": "OutputVideoSensitiveContentDetected", "message": "内容审核未通过"}})
    assert ark_bad["state"] == "failed" and "内容审核未通过" in ark_bad["error"]
    assert parse_video_gen_response("ark", {"status": "expired"})["state"] == "failed"

    kling_ok = parse_video_gen_response(
        "kling", {"code": 0, "data": [{
            "id": "k-1", "status": "succeeded",
            "outputs": [{"type": "video", "url": "https://cdn/k.mp4"}]}]})
    assert kling_ok["state"] == "success" and kling_ok["url"] == "https://cdn/k.mp4"
    assert parse_video_gen_response(
        "kling", {"code": 0, "data": [{"id": "k-1", "status": "processing"}]})["state"] == "pending"
    assert parse_video_gen_response(
        "kling", {"code": 0, "data": [{"id": "k-1", "status": "submitted"}]})["state"] == "pending"
    kling_bad = parse_video_gen_response("kling", {"code": 1002, "message": "鉴权失败"})
    assert kling_bad["state"] == "failed" and "鉴权失败" in kling_bad["error"]
    kling_fail = parse_video_gen_response(
        "kling", {"code": 0, "data": [{"id": "k-1", "status": "failed", "message": "生成失败"}]})
    assert kling_fail["state"] == "failed" and "生成失败" in kling_fail["error"]


def test_parse_video_gen_submit_per_protocol():
    assert parse_video_gen_submit("zhipu", {"id": "t1"}) == {"task_id": "t1"}
    assert parse_video_gen_submit("ark", {"id": "cgt-1"}) == {"task_id": "cgt-1"}
    assert parse_video_gen_submit("kling", {"code": 0, "data": {"id": "k1", "status": "submitted"}}) == {"task_id": "k1"}
    bad = parse_video_gen_submit("kling", {"code": 1201, "message": "参数错误"})
    assert "参数错误" in bad["error"]
    assert "未返回任务 id" in parse_video_gen_submit("ark", {})["error"]


def test_tool_ark_submits_polls_and_saves(fake_http, tmp_uploads, record_spy):
    posts, polls = [], []

    def _post(url, json_body, headers):
        posts.append((url, json_body, headers))
        return _FakeResponse(200, {"id": "cgt-9"})

    def _get(url, headers):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4-bytes", headers={"content-type": "video/mp4"})
        polls.append(url)
        return _FakeResponse(200, {"status": "succeeded", "content": {"video_url": "https://cdn.example/a.mp4"}})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    cfg = _cfg(protocol="ark", base_url="https://ark.example/api/v3",
               api_key="ark-key", model="doubao-seedance-1-0-pro-250528")
    r = _run_tool(cfg, prompt="海边日落", size="720x1280", duration=10)
    assert r.success, r.message
    assert posts[0][0] == "https://ark.example/api/v3/contents/generations/tasks"
    assert posts[0][1]["content"][0] == {"type": "text", "text": "海边日落"}
    assert posts[0][1]["ratio"] == "9:16" and posts[0][1]["duration"] == 10
    assert posts[0][2] == {"Authorization": "Bearer ark-key"}
    assert polls[0] == "https://ark.example/api/v3/contents/generations/tasks/cgt-9"
    assert r.data["task_id"] == "cgt-9" and r.data["path"].endswith(".mp4")
    assert record_spy == [r.data["path"]]


def test_tool_kling_first_last_frame_submits_polls_and_saves(fake_http, tmp_uploads, record_spy):
    d = tmp_uploads / CONV
    d.mkdir(parents=True, exist_ok=True)
    (d / "a.png").write_bytes(b"\x89PNG first")
    (d / "b.png").write_bytes(b"\x89PNG last")
    posts, polls = [], []

    def _post(url, json_body, headers):
        posts.append((url, json_body, dict(headers)))
        return _FakeResponse(200, {"code": 0, "data": {"id": "kt-1", "status": "submitted"}})

    def _get(url, headers):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        polls.append(url)
        return _FakeResponse(200, {"code": 0, "data": [{
            "id": "kt-1", "status": "succeeded",
            "outputs": [{"type": "video", "url": "https://cdn.example/k.mp4"}]}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    cfg = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
               api_key="kk-1", model="kling-2.6", size="1920x1080")
    r = _run_tool(cfg, prompt="过渡", image=f"uploads/{CONV}/a.png",
                  last_frame=f"uploads/{CONV}/b.png", duration=10)
    assert r.success, r.message
    assert posts[0][0] == "https://api-beijing.klingai.com/image-to-video/kling-2.6"
    assert posts[0][1]["contents"][1]["type"] == "first_frame"
    assert posts[0][1]["contents"][1]["url"].startswith("data:image/png;base64,")
    assert posts[0][1]["contents"][2]["type"] == "last_frame"
    assert posts[0][1]["settings"]["duration"] == 10
    assert posts[0][1]["settings"]["resolution"] == "1080p"
    assert posts[0][2]["Authorization"] == "Bearer kk-1"
    assert polls[0] == "https://api-beijing.klingai.com/tasks?task_ids=kt-1"
    assert r.data["task_id"] == "kt-1"
    assert record_spy == [r.data["path"]]


def test_tool_kling_duration_follows_model(fake_http, tmp_uploads, record_spy):
    posts = []

    def _post(url, json_body, headers):
        posts.append(json_body)
        return _FakeResponse(200, {"code": 0, "data": {"id": "kt-3", "status": "submitted"}})

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        return _FakeResponse(200, {"code": 0, "data": [{
            "id": "kt-3", "status": "succeeded",
            "outputs": [{"type": "video", "url": "https://cdn.example/v.mp4"}]}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    cfg26 = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
                 api_key="kk", model="kling-2.6")
    bad = _run_tool(cfg26, prompt="cat", duration=3)
    assert not bad.success and "仅支持 5 / 10 秒" in bad.message

    cfg45 = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
                 api_key="kk", model="kling-4.5-preview", size="1280x720")
    r = _run_tool(cfg45, prompt="cat", duration=3)
    assert r.success, r.message
    assert posts[0]["settings"]["duration"] == 3
    assert posts[0]["settings"]["resolution"] == "480p"
    assert record_spy == [r.data["path"]]


def test_tool_kling_resume_by_task_id(fake_http, tmp_uploads, record_spy):
    posts, polls = [], []

    def _post(*a, **k):
        posts.append(1)
        return _FakeResponse(500)

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        polls.append(url)
        return _FakeResponse(200, {"code": 0, "data": [{
            "id": "kt-9", "status": "succeeded",
            "outputs": [{"type": "video", "url": "https://cdn.example/done.mp4"}]}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    cfg = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
               api_key="kk-1", model="kling-2.6")
    r = _run_tool(cfg, prompt="", task_id="kt-9")
    assert r.success, r.message
    assert posts == []
    assert polls[0] == "https://api-beijing.klingai.com/tasks?task_ids=kt-9"
    assert record_spy == [r.data["path"]]


def test_tool_kling_query_error_code_returns_error(fake_http, tmp_uploads):
    posts = []

    def _post(url, json_body, headers):
        posts.append(url)
        return _FakeResponse(200, {"code": 0, "data": {"id": "kt-missing"}})

    def _get(url, headers=None):
        return _FakeResponse(200, {"code": 1202, "message": "任务不存在"})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    cfg = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
               api_key="kk-1", model="kling-2.6")
    r = _run_tool(cfg, prompt="cat")
    assert not r.success
    assert "1202" in r.message and "任务不存在" in r.message
    assert r.data["task_id"] == "kt-missing"


def test_tool_kling_rejects_webp_reference(fake_http, tmp_uploads):
    d = tmp_uploads / CONV
    d.mkdir(parents=True, exist_ok=True)
    (d / "seed.webp").write_bytes(b"RIFF webp")
    called = []

    def _post(*a, **k):
        called.append(1)
        return _FakeResponse(500)

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = lambda url, headers=None: _FakeResponse(500)
    cfg = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
               api_key="kk-1", model="kling-2.6")
    r = _run_tool(cfg, prompt="cat", image=f"uploads/{CONV}/seed.webp")
    assert not r.success and "jpg/png" in r.message
    assert not called


def test_tool_kling_rejects_webp_data_url(fake_http, tmp_uploads):
    called = []

    def _post(*a, **k):
        called.append(1)
        return _FakeResponse(500)

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = lambda url, headers=None: _FakeResponse(500)
    cfg = _cfg(protocol="kling", base_url="https://api-beijing.klingai.com",
               api_key="kk-1", model="kling-2.6")
    r = _run_tool(cfg, prompt="cat", image="data:image/webp;base64,QUJD")
    assert not r.success and "jpg/png" in r.message
    assert not called


def test_tool_zhipu_accepts_webp_reference(fake_http, tmp_uploads, record_spy):
    d = tmp_uploads / CONV
    d.mkdir(parents=True, exist_ok=True)
    (d / "seed.webp").write_bytes(b"RIFF webp")
    sent = {}

    def _post(url, json_body, headers):
        sent.update(json_body)
        return _FakeResponse(200, {"id": "t-w"})

    def _get(url, headers=None):
        if "cdn.example" in url:
            return _FakeResponse(200, content=b"mp4", headers={"content-type": "video/mp4"})
        return _FakeResponse(200, {"task_status": "SUCCESS", "video_result": [{"url": "https://cdn.example/w.mp4"}]})

    _FakeAsyncClient.post_fn = _post
    _FakeAsyncClient.get_fn = _get
    r = _run_tool(_cfg(), prompt="动起来", image=f"uploads/{CONV}/seed.webp")
    assert r.success, r.message
    assert sent["image_url"].startswith("data:image/webp;base64,")


def test_config_api_masks_kling_keys(monkeypatch):
    import backend.config as cfgmod
    import backend.main as mainmod

    stored = {"video_gen": {
        "protocol": "kling", "provider_id": "", "base_url": "https://api-beijing.klingai.com",
        "api_key": "kling-key-1234", "access_key": "ak-123456", "secret_key": "sk-abcdef",
        "model": "kling-2.6", "size": "1280x720", "duration": 5, "fps": 30,
        "with_audio": False, "quality": "",
        "async": {"poll_interval_s": 5, "timeout_s": 600},
    }}
    monkeypatch.setattr(mainmod, "load_config", lambda: json.loads(json.dumps(stored)))
    monkeypatch.setattr(cfgmod, "save_config", lambda c: stored.clear() or stored.update(c))

    view = asyncio.run(mainmod.api_config_get())["video_gen"]
    assert view["protocol"] == "kling"
    assert view["api_key"] == "****1234"
    assert "access_key" not in view and "secret_key" not in view
    assert view["configured"] is True

    asyncio.run(mainmod.api_config_put({"video_gen": {
        "protocol": "kling", "api_key": "kling-key-new-9999", "model": "kling-4.0"}}))
    vg = stored["video_gen"]
    assert vg["protocol"] == "kling"
    assert vg["api_key"] == "kling-key-new-9999"
    assert vg["model"] == "kling-4.0"


def test_ensure_video_gen_defaults_normalizes_protocol():
    from backend.config import _ensure_video_gen_defaults

    m = {}
    _ensure_video_gen_defaults(m)
    assert m["video_gen"]["protocol"] == "zhipu"
    assert "access_key" not in m["video_gen"] and "secret_key" not in m["video_gen"]

    m2 = {"video_gen": {"protocol": " Kling ", "api_key": "  kk  ", "model": " kling-2.6 "}}
    _ensure_video_gen_defaults(m2)
    vg = m2["video_gen"]
    assert vg["protocol"] == "kling"
    assert vg["api_key"] == "kk" and vg["model"] == "kling-2.6"

    m3 = {"video_gen": {"protocol": "openai"}}
    _ensure_video_gen_defaults(m3)
    assert m3["video_gen"]["protocol"] == "zhipu"
