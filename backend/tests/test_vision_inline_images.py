import asyncio
import json
import os
import tempfile
from types import SimpleNamespace

import backend.orchestration.role_runner as role_runner
from backend.core.context import fsm_ctx_var, fsm_state_var
from backend.orchestration.state import PipelineState
from backend.tools import tool_registry
from backend.tools.base import Tool, ToolResult
from backend.tools.semantic_tasks import VisionAnalyzeTool

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
DATA_URL = "data:image/png;base64," + "A" * 32


class FakeLLM:
    def __init__(self):
        self.kw = None

    async def chat_completion(self, **kwargs):
        self.kw = kwargs
        return "图片描述：一个报错弹窗"


def _vision_ctx(workspace="", multimodal=True, llm=None):
    return SimpleNamespace(
        workspace=workspace,
        images=[],
        config={"roles": {"main": {"multimodal": multimodal}}, "providers": []},
        conv_id="c1",
        memory=None,
        llm_manager=llm or FakeLLM(),
    )


def _run_vision(kwargs, ctx):
    token = fsm_ctx_var.set(ctx)
    try:
        return asyncio.run(VisionAnalyzeTool().execute(**kwargs))
    finally:
        fsm_ctx_var.reset(token)


def _write_png(path):
    with open(path, "wb") as f:
        f.write(PNG_BYTES)
    return path


def test_multimodal_role_inlines_original_image():
    """多模态角色自己看图：不调 inspector，原图随 data.inline_images 交回调用方。"""
    with tempfile.TemporaryDirectory() as d:
        p = _write_png(os.path.join(d, "shot.png"))
        llm = FakeLLM()
        r = _run_vision({"path": p}, _vision_ctx(workspace=d, llm=llm))
        assert r.success
        assert llm.kw is None
        assert len(r.data["inline_images"]) == 1
        assert r.data["inline_images"][0].startswith("data:image/png;base64,")
        assert "原图已直接放进你的上下文" in r.message


def test_non_multimodal_role_still_uses_inspector():
    with tempfile.TemporaryDirectory() as d:
        p = _write_png(os.path.join(d, "shot.png"))
        llm = FakeLLM()
        r = _run_vision({"path": p}, _vision_ctx(workspace=d, multimodal=False, llm=llm))
        assert r.success
        assert llm.kw is not None
        assert llm.kw["messages"][1]["images"][0].startswith("data:image/png;base64,")
        assert "inline_images" not in (r.data or {})
        assert r.data["description"] == "图片描述：一个报错弹窗"


def test_take_inline_images_strips_base64_from_data():
    result = ToolResult(success=True, data={"inline_images": [DATA_URL], "question": "q"})
    assert role_runner._take_inline_images(result) == [DATA_URL]
    assert "inline_images" not in result.data
    assert result.data == {"question": "q"}


def test_take_inline_images_ignores_other_data():
    assert role_runner._take_inline_images(ToolResult(success=True, data={"description": "x"})) == []
    assert role_runner._take_inline_images(ToolResult(success=True, data=None)) == []
    assert role_runner._take_inline_images(ToolResult(success=True, data={"inline_images": []})) == []


def test_inline_vision_limit_reads_guards_config():
    assert role_runner._inline_vision_limit({}) == 8
    assert role_runner._inline_vision_limit({"guards": {"inline_vision_max_images": 2}}) == 2
    assert role_runner._inline_vision_limit({"guards": {"inline_vision_max_images": "bad"}}) == 8
    assert role_runner._inline_vision_limit({"guards": {"inline_vision_max_images": 0}}) == 0


def _tool_call(call_id="call-1"):
    return [{
        "id": call_id,
        "type": "function",
        "function": {"name": "fake_vision", "arguments": "{}"},
    }]


def test_compact_boundary_skips_inline_image_message():
    """内联图片消息不是「当轮任务指令」，不能当压缩边界吞掉全部工具轮。"""
    msgs = [
        {"role": "user", "content": "任务"},
        {"role": "assistant", "content": "", "tool_calls": _tool_call("c1")},
        {"role": "tool", "tool_call_id": "c1", "content": "{}"},
        {"role": "user", "content": "（vision_analyze 取回 1 张图片）", "images": [DATA_URL]},
        {"role": "assistant", "content": "", "tool_calls": _tool_call("c2")},
        {"role": "tool", "tool_call_id": "c2", "content": "{}"},
    ]
    prefix, middle, tail = role_runner._split_messages_for_compact(msgs, 1)
    assert prefix == [msgs[0]]
    assert msgs[3] in middle
    assert tail == [msgs[4], msgs[5]]


class _InlineVisionTool(Tool):
    name = "fake_vision"
    description = "fake vision"
    parameters = {"type": "object", "properties": {}}

    async def execute(self, **kwargs) -> ToolResult:
        return ToolResult(success=True, message="已取到 1 张图片", data={"inline_images": [DATA_URL]})


_SCHEMAS = [{
    "type": "function",
    "function": {"name": "fake_vision", "description": "fake vision",
                 "parameters": {"type": "object", "properties": {}}},
}]


class _ScriptedLLM:
    def __init__(self, scripts):
        self._scripts = list(scripts)
        self.calls = 0
        self.messages_seen = []

    async def stream_chat_with_tools(self, **kwargs):
        self.messages_seen.append([dict(m) for m in kwargs.get("messages") or []])
        index = self.calls if self.calls < len(self._scripts) else len(self._scripts) - 1
        self.calls += 1
        for item in self._scripts[index]:
            yield item


def _run_inline_turn(scripts, config=None, workspace=None):
    llm = _ScriptedLLM(scripts)

    async def _inner():
        with tempfile.TemporaryDirectory() as tmpdir:
            workdir = workspace or tmpdir
            ctx = SimpleNamespace(
                websocket=None,
                conv_id="conv-inline",
                llm_manager=llm,
                memory=SimpleNamespace(data_dir=tmpdir),
                config=config or {},
                workspace=workdir,
                project_info={},
                reasoning_effort="",
                steer_force_done=False,
            )
            rc = SimpleNamespace(
                role="main",
                model="test-model",
                api_key="test-key",
                base_url="http://127.0.0.1",
                api_format="chat_completions",
                provider_id="",
                reasoning_effort="",
            )
            state = PipelineState(conv_id="conv-inline")
            state.active_role = "main"
            tok_s = fsm_state_var.set(state)
            tok_c = fsm_ctx_var.set(ctx)
            try:
                result = await role_runner.run_role_turn(
                    state, ctx, rc, [{"role": "user", "content": "看图"}], _SCHEMAS,
                )
            finally:
                fsm_state_var.reset(tok_s)
                fsm_ctx_var.reset(tok_c)
            return result, llm

    return asyncio.run(_inner())


def test_inline_images_injected_as_user_message():
    """工具取回的图片以 user 附图注入上下文，base64 不进 tool 正文。"""
    tool_registry.register(_InlineVisionTool())
    try:
        scripts = [
            [("tool_calls", _tool_call("c1")), ("finish_reason", "tool_calls")],
            [("content", "结论"), ("finish_reason", "stop")],
        ]
        result, llm = _run_inline_turn(scripts)
    finally:
        tool_registry._tools.pop("fake_vision", None)

    second = llm.messages_seen[1]
    inline = [m for m in second if m.get("role") == "user" and m.get("images")]
    assert len(inline) == 1
    assert inline[0]["images"] == [DATA_URL]
    assert "vision_analyze" in inline[0]["content"]
    tool_msgs = [m for m in second if m.get("role") == "tool"]
    assert tool_msgs
    assert all("base64" not in (m.get("content") or "") for m in tool_msgs)
    assert result["text"].strip() == "结论"


def test_real_vision_tool_end_to_end_inlines_image():
    """真实 vision_analyze + 多模态角色：工具层与 runner 层的 inline_images 约定串通。"""
    with tempfile.TemporaryDirectory() as ws:
        p = _write_png(os.path.join(ws, "shot.png"))
        previous = tool_registry.get("vision_analyze")
        tool_registry.register(VisionAnalyzeTool())
        try:
            scripts = [
                [("tool_calls", [{
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "vision_analyze", "arguments": json.dumps({"path": p})},
                }]), ("finish_reason", "tool_calls")],
                [("content", "结论"), ("finish_reason", "stop")],
            ]
            result, llm = _run_inline_turn(
                scripts,
                config={"roles": {"main": {"multimodal": True}}, "providers": []},
                workspace=ws,
            )
        finally:
            if previous is not None:
                tool_registry.register(previous)
            else:
                tool_registry._tools.pop("vision_analyze", None)

    second = llm.messages_seen[1]
    inline = [m for m in second if m.get("role") == "user" and m.get("images")]
    assert len(inline) == 1
    assert inline[0]["images"][0].startswith("data:image/png;base64,")
    assert result["text"].strip() == "结论"
