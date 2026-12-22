# -*- coding: utf-8 -*-
import asyncio
import os
import tempfile
from types import SimpleNamespace

from backend.core.context import fsm_ctx_var
from backend.orchestration.fsm import FsmContext, _history_messages, resolve_image_ref, _tools_for_ctx
from backend.tools.semantic_tasks import VisionAnalyzeTool

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


class FakeMemory:
    def __init__(self, rows, by_id=None):
        self.rows = rows
        self.by_id = by_id or {}

    def get_recent_messages(self, conv_id, tail=40):
        return list(self.rows)

    def get_message_by_id(self, conv_id, msg_id):
        try:
            return self.by_id.get(int(msg_id))
        except (TypeError, ValueError):
            return None


class FakeLLM:
    def __init__(self):
        self.kw = None

    async def chat_completion(self, **kwargs):
        self.kw = kwargs
        return "图片描述：一个报错弹窗"


def _ctx(rows, workspace=""):
    return FsmContext(websocket=None, memory=FakeMemory(rows), llm_manager=None,
                      config={"roles": {}, "providers": []}, conv_id="c1",
                      workspace=workspace)


def _image_row(content="报错了", images=None, msg_id=1):
    return {"id": msg_id, "role": "user", "content": content, "msg_type": "normal",
            "speaker": "user", "image_desc": "",
            "images": ["uploads/c1/a.png"] if images is None else images}


def _write_png(path):
    with open(path, "wb") as f:
        f.write(PNG_BYTES)
    return path


def _vision_ctx(workspace="", images=None, llm=None, memory=None):
    return SimpleNamespace(workspace=workspace, images=list(images or []),
                           config={"roles": {}, "providers": []}, conv_id="c1",
                           memory=memory, llm_manager=llm or FakeLLM())


def _run_vision(kwargs, ctx):
    token = fsm_ctx_var.set(ctx)
    try:
        return asyncio.run(VisionAnalyzeTool().execute(**kwargs))
    finally:
        fsm_ctx_var.reset(token)


class _Session:
    """模拟一次真实会话的请求上下文（授权通道依赖 conv_id/ws/config）。"""

    def __init__(self, workspace, mode="yolo"):
        self.workspace = workspace
        self.mode = mode
        self._tokens = []

    def __enter__(self):
        from backend.core.context import config_var, parent_conv_id_var, workspace_var, ws_var

        cfg = {"permission_mode": self.mode, "roles": {}, "providers": []}
        for var, value in (
            (parent_conv_id_var, "c1"),
            (ws_var, self.workspace),
            (workspace_var, self.workspace),
            (config_var, cfg),
        ):
            self._tokens.append((var, var.set(value)))
        return self

    def __exit__(self, *exc):
        from backend.core.context import _conv_denied_dirs, _conv_granted_dirs

        for var, token in reversed(self._tokens):
            var.reset(token)
        _conv_granted_dirs.pop("c1", None)
        _conv_denied_dirs.pop("c1", None)
        return False


def test_history_notes_history_images():
    msgs = _history_messages(SimpleNamespace(), _ctx([_image_row()]), viewer_role="main")
    assert len(msgs) == 1
    content = msgs[0]["content"]
    assert "附有 1 张图片" in content
    assert "uploads/c1/a.png" in content
    assert "vision_analyze" in content
    assert "该消息 id=1（最近一条带图消息）" in content
    assert "msg_id=1" in content
    assert "本轮" not in content


def test_history_image_notes_all_point_to_latest_image_message():
    """多条带图历史消息并存时，取图指引统一指向最近一条带图消息的 id。"""
    rows = [
        _image_row(content="第一张", msg_id=1),
        {"id": 2, "role": "user", "content": "中间一条文字", "msg_type": "normal",
         "speaker": "user"},
        _image_row(content="第二张", msg_id=3),
    ]
    msgs = _history_messages(SimpleNamespace(), _ctx(rows), viewer_role="main")
    assert len(msgs) == 3
    first, last = msgs[0]["content"], msgs[2]["content"]
    assert "msg_id=3" in first
    assert "该 id 是最近一条带图消息的 id" in first
    assert "该消息 id=3（最近一条带图消息）" in last
    assert "msg_id=1" not in first
    assert "msg_id=1" not in last
    assert "中间一条文字" in msgs[1]["content"]


def test_history_latest_image_message_ignores_empty_images():
    """images 列表全为空串的消息不产出注释，也不参与「最近一条带图消息」判定。"""
    rows = [
        _image_row(content="有图", msg_id=4),
        {"id": 5, "role": "user", "content": "空图片列表", "msg_type": "normal",
         "speaker": "user", "images": [""]},
    ]
    msgs = _history_messages(SimpleNamespace(), _ctx(rows), viewer_role="main")
    assert "该消息 id=4（最近一条带图消息）" in msgs[0]["content"]
    assert "msg_id=4" in msgs[0]["content"]
    assert msgs[1]["content"] == "空图片列表"


def test_current_image_note_only_for_multimodal_role():
    from backend.orchestration.fsm import _current_image_note

    cfg = {"roles": {"main": {"multimodal": True}, "worker": {"multimodal": False}}}
    assert _current_image_note(["a.png"], "main", cfg) == "\n\n（本轮随消息附有 1 张图片，已直接提供）"
    assert "2 张图片" in _current_image_note(["a.png", "b.png"], "main", cfg)
    assert _current_image_note(["a.png"], "worker", cfg) == ""
    assert _current_image_note([], "main", cfg) == ""


def test_vision_analyze_reads_images_by_msg_id():
    with tempfile.TemporaryDirectory() as d:
        p = _write_png(os.path.join(d, "shot.png"))
        mem = FakeMemory([], by_id={7: {"id": 7, "images": [p]}})
        llm = FakeLLM()
        r = _run_vision({"msg_id": 7}, _vision_ctx(workspace=d, llm=llm, memory=mem))
        assert r.success
        sent = llm.kw["messages"][1]["images"]
        assert len(sent) == 1
        assert sent[0].startswith("data:image/png;base64,")


def test_vision_analyze_msg_id_without_images_reports():
    mem = FakeMemory([], by_id={7: {"id": 7, "images": []}})
    r = _run_vision({"msg_id": 7}, _vision_ctx(memory=mem))
    assert not r.success
    assert "未附带图片" in r.message


def test_vision_analyze_msg_id_outside_workspace_needs_authorization():
    """工作区外图片不再硬性拒绝：无会话授权上下文时报用户拒绝，而非「路径越界」。"""
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        mem = FakeMemory([], by_id={9: {"id": 9, "images": [p]}})
        r = _run_vision({"msg_id": 9}, _vision_ctx(workspace=ws, memory=mem))
        assert not r.success
        assert "拒绝" in r.message
        assert "越界" not in r.message


def test_vision_analyze_msg_id_outside_workspace_allowed_when_authorized():
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        mem = FakeMemory([], by_id={9: {"id": 9, "images": [p]}})
        llm = FakeLLM()
        with _Session(ws):
            r = _run_vision({"msg_id": 9}, _vision_ctx(workspace=ws, memory=mem, llm=llm))
        assert r.success
        assert llm.kw["messages"][1]["images"][0].startswith("data:image/png;base64,")


def test_history_image_marks_multiple_urls():
    row = _image_row(content="看这两张",
                     images=["https://example.com/a.png", "https://example.com/b.png"])
    msgs = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")
    assert "附有 2 张图片" in msgs[0]["content"]
    assert "https://example.com/a.png" in msgs[0]["content"]


def test_history_image_only_message_not_dropped():
    msgs = _history_messages(SimpleNamespace(), _ctx([_image_row(content="")]),
                             viewer_role="main")
    assert len(msgs) == 1
    assert msgs[0]["role"] == "user"
    assert "附有 1 张图片" in msgs[0]["content"]


def test_history_without_images_unchanged():
    row = {"id": 1, "role": "user", "content": "普通消息", "msg_type": "normal",
           "speaker": "user"}
    msgs = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")
    assert msgs[0]["content"] == "普通消息"


def test_history_addressee_wrap_before_image_note():
    row = _image_row(content="给专家看看")
    row["addressee"] = "expert"
    msgs = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")
    content = msgs[0]["content"]
    assert content.startswith("【历史消息：用户当时对「专家」说（非你所说，仅供背景参考）】\n给专家看看")
    assert "附有 1 张图片" in content


def test_strip_image_notes_recovers_plain_text():
    """历史注入的图片注释可被完整剥离回正文（当轮去重比较的前提）。"""
    from backend.orchestration.fsm import _strip_image_notes, _strip_time_stamp

    content = _history_messages(SimpleNamespace(), _ctx([_image_row(content="报错了")]),
                                viewer_role="main")[0]["content"]
    assert "附有 1 张图片" in content
    assert _strip_image_notes(_strip_time_stamp(content)) == "报错了"


def test_strip_image_notes_recovers_text_with_image_desc():
    """图片注释 + 识图结果叠加时同样剥离干净。"""
    from backend.orchestration.fsm import _strip_image_notes, _strip_time_stamp

    row = _image_row(content="报错了")
    row["image_desc"] = "报错弹窗（含堆栈）"
    content = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")[0]["content"]
    assert "附有 1 张图片" in content
    assert "识图结果" in content
    assert _strip_image_notes(_strip_time_stamp(content)) == "报错了"


def test_resolve_image_ref_variants():
    assert resolve_image_ref("data:image/png;base64,AAAA") == ""
    assert resolve_image_ref("https://example.com/a.png") == "https://example.com/a.png"
    assert resolve_image_ref("") == ""
    with tempfile.TemporaryDirectory() as d:
        p = _write_png(os.path.join(d, "shot.png"))
        assert resolve_image_ref(p) == os.path.normpath(p)
        assert resolve_image_ref("shot.png", workspace=d) == os.path.normpath(p)
        assert resolve_image_ref("missing.png", workspace=d) == ""


def test_vision_analyze_reads_local_path():
    with tempfile.TemporaryDirectory() as d:
        p = _write_png(os.path.join(d, "shot.png"))
        llm = FakeLLM()
        r = _run_vision({"path": p}, _vision_ctx(workspace=d, llm=llm))
        assert r.success
        assert "图片描述" in r.message
        sent = llm.kw["messages"][1]["images"]
        assert len(sent) == 1
        assert sent[0].startswith("data:image/png;base64,")


def test_vision_analyze_reads_relative_path_with_question():
    with tempfile.TemporaryDirectory() as d:
        _write_png(os.path.join(d, "sub.png"))
        llm = FakeLLM()
        r = _run_vision({"paths": ["sub.png"], "question": "抠图干净吗"},
                        _vision_ctx(workspace=d, llm=llm))
        assert r.success
        assert llm.kw["messages"][1]["content"] == "抠图干净吗"


def test_vision_analyze_outside_workspace_needs_authorization():
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        r = _run_vision({"path": p}, _vision_ctx(workspace=ws))
        assert not r.success
        assert "拒绝" in r.message
        assert "越界" not in r.message


def test_vision_analyze_outside_workspace_allowed_when_authorized():
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        llm = FakeLLM()
        with _Session(ws):
            r = _run_vision({"path": p}, _vision_ctx(workspace=ws, llm=llm))
        assert r.success
        assert len(llm.kw["messages"][1]["images"]) == 1


def test_vision_analyze_uses_shared_access_channel(monkeypatch):
    """工作区外图片走的是 file_read 同一条授权通道（同函数、同 tool_name 语义）。"""
    from backend.tools import file_tools

    calls = []
    real = file_tools._require_access

    async def _spy(full, display, tool):
        calls.append((os.path.abspath(full), tool))
        return await real(full, display, tool)

    monkeypatch.setattr(file_tools, "_require_access", _spy)
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        with _Session(ws):
            r = _run_vision({"path": p}, _vision_ctx(workspace=ws))
        assert r.success
        assert calls == [(os.path.abspath(p), "vision_analyze")]


def test_vision_analyze_outside_workspace_allowed_in_plan_mode():
    """plan 模式对只读工具（file_read / vision_analyze）同样放行。"""
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        with _Session(ws, mode="plan"):
            r = _run_vision({"path": p}, _vision_ctx(workspace=ws))
        assert r.success


def test_vision_analyze_denied_dir_skips_request():
    with tempfile.TemporaryDirectory() as ws, tempfile.TemporaryDirectory() as other:
        p = _write_png(os.path.join(other, "shot.png"))
        with _Session(ws):
            from backend.core.context import record_denied_dir

            record_denied_dir(p)
            r = _run_vision({"path": p}, _vision_ctx(workspace=ws))
        assert not r.success
        assert "拒绝" in r.message


def test_vision_analyze_rejects_non_image_ext():
    with tempfile.TemporaryDirectory() as ws:
        p = os.path.join(ws, "note.txt")
        with open(p, "w", encoding="utf-8") as f:
            f.write("hi")
        r = _run_vision({"path": p}, _vision_ctx(workspace=ws))
        assert not r.success
        assert "不支持的图片格式" in r.message


def test_vision_analyze_reports_missing_file():
    with tempfile.TemporaryDirectory() as ws:
        r = _run_vision({"path": "nope.png"}, _vision_ctx(workspace=ws))
        assert not r.success
        assert "无法定位" in r.message


def test_vision_analyze_falls_back_to_current_images():
    llm = FakeLLM()
    r = _run_vision({}, _vision_ctx(images=["data:image/png;base64,AAAA"], llm=llm))
    assert r.success
    assert llm.kw["messages"][1]["images"] == ["data:image/png;base64,AAAA"]


def test_vision_analyze_without_images_reports_guidance():
    r = _run_vision({}, _vision_ctx())
    assert not r.success
    assert "path/paths" in r.message


def test_vision_analyze_accepts_http_url():
    llm = FakeLLM()
    r = _run_vision({"path": "https://example.com/a.png"}, _vision_ctx(llm=llm))
    assert r.success
    assert llm.kw["messages"][1]["images"] == ["https://example.com/a.png"]


def test_multimodal_role_keeps_vision_tool():
    ctx = SimpleNamespace(config={"roles": {"main": {"multimodal": True}}},
                          conv_id="c1", memory=None)
    from backend.tools.base import strip_tool_prefix

    names = [strip_tool_prefix(s["function"]["name"])
             for s in _tools_for_ctx(ctx, "main", solo=True)]
    assert "vision_analyze" in names


def test_history_injection_carries_no_time_tag():
    """带 created_at 的历史消息注入不再带时间标签；旧标签仍可剥离，当轮去重仍生效。"""
    from backend.orchestration.fsm import _strip_image_notes, _strip_time_stamp

    row = _image_row(content="报错了")
    row["created_at"] = "2026-10-23T09:36:00+00:00"
    content = _history_messages(SimpleNamespace(), _ctx([row]), viewer_role="main")[0]["content"]
    assert "<sys_msg>" not in content
    assert "2026-10-23" not in content
    assert _strip_image_notes(_strip_time_stamp(content)) == "报错了"
    legacy = "<sys_msg><time>2026-10-23 17:36</time></sys_msg>\n报错了"
    assert _strip_time_stamp(legacy) == "报错了"


def test_vision_analyze_uses_low_effort_and_4k_budget():
    llm = FakeLLM()
    r = _run_vision({}, _vision_ctx(images=["data:image/png;base64,AAAA"], llm=llm))
    assert r.success
    assert llm.kw["max_tokens"] == 4096
    assert llm.kw["reasoning_effort"] == "low"


def test_vision_low_effort_translated_for_three_api_formats():
    from backend.llm.anthropic import build_payload
    from backend.llm.client import _build_reasoning_kwargs

    cc = _build_reasoning_kwargs("chat_completions", "glm-5.3-flash", "low", "zhipu", [])
    assert cc["extra_body"]["reasoning_effort"] == "low"
    assert _build_reasoning_kwargs(
        "responses", "gpt-5", "low", "", []) == {"reasoning": {"effort": "low"}}
    an = _build_reasoning_kwargs("anthropic", "claude-sonnet-4", "low", "", [])
    assert an["output_config"] == {"effort": "low"}
    payload = build_payload(
        messages=[{"role": "user", "content": "hi"}], model="claude-sonnet-4",
        max_tokens=4096, reasoning_effort="low")
    assert payload["max_tokens"] == 4096
    assert payload["thinking"] == {"type": "enabled", "budget_tokens": 2048}


def test_responses_input_keeps_user_images_as_input_image():
    from backend.llm.client import _to_responses_input

    msgs = [{"role": "system", "content": "sys"},
            {"role": "user", "content": "看图", "images": ["data:image/png;base64,AAAA"]}]
    instructions, items = _to_responses_input(msgs)
    assert instructions == "sys"
    assert items[0]["role"] == "user"
    assert items[0]["content"] == [
        {"type": "input_text", "text": "看图"},
        {"type": "input_image", "image_url": "data:image/png;base64,AAAA"},
    ]


def test_responses_input_plain_text_stays_string():
    from backend.llm.client import _to_responses_input

    instructions, items = _to_responses_input([{"role": "user", "content": "hi"}])
    assert instructions == ""
    assert items == [{"type": "message", "role": "user", "content": "hi"}]


def test_responses_input_converts_openai_content_array():
    from backend.llm.client import _to_responses_input

    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "看到了"},
        {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}},
    ]}]
    _instructions, items = _to_responses_input(msgs)
    assert items[0]["content"] == [
        {"type": "input_text", "text": "看到了"},
        {"type": "input_image", "image_url": "https://example.com/a.png"},
    ]


def test_responses_input_image_url_sources():
    from backend.llm.client import _to_responses_input

    msgs = [{"role": "user", "content": "x", "images": [
        "https://example.com/b.png",
        {"type": "base64", "media_type": "image/jpeg", "data": "BBBB"},
    ]}]
    _instructions, items = _to_responses_input(msgs)
    urls = [p["image_url"] for p in items[0]["content"] if p["type"] == "input_image"]
    assert urls == ["https://example.com/b.png", "data:image/jpeg;base64,BBBB"]


def test_responses_input_tool_roundtrip_unchanged():
    from backend.llm.client import _to_responses_input

    msgs = [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "", "tool_calls": [
            {"id": "call_1", "type": "function",
             "function": {"name": "read_file", "arguments": "{\"path\": \"a\"}"}},
        ]},
        {"role": "tool", "tool_call_id": "call_1", "content": "ok"},
    ]
    _instructions, items = _to_responses_input(msgs)
    assert items[1] == {"type": "message", "role": "assistant", "content": ""}
    assert items[2]["type"] == "function_call"
    assert items[2]["call_id"] == "call_1"
    assert items[3] == {"type": "function_call_output", "call_id": "call_1", "output": "ok"}


def test_messages_with_images_chat_format_unchanged():
    from backend.llm.client import _messages_with_images

    out = _messages_with_images([
        {"role": "user", "content": "看图", "images": ["data:image/png;base64,AAAA"]}])
    assert out[0]["content"] == [
        {"type": "text", "text": "看图"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
    ]
    assert "images" not in out[0]
