# -*- coding: utf-8 -*-
import json
import os
import sys

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

from backend.orchestration import side_chat
from backend.orchestration.role_runner import (
    _is_unexecuted_toolcall_xml,
    _leak_prefix_start,
    _leak_tag_start,
    _normalize_leak_markup,
    _parse_xml_toolcalls,
    _sanitize_unexecuted_toolcall,
)

_CREDS = (
    "deepseek-v4.1-flash-public",
    "sk-test",
    "https://api.deepseek.com/v1",
    "chat_completions",
    "deepseek",
)

SAMPLE = (
    '<|DSML| calls>\n'
    '<|DSML| invoke name="grep">\n'
    '<|DSML| parameter name="include" string="true">tmAuditServiceImpl.java</|DSML| parameter>\n'
    '<|DSML| parameter name="limit" string="false">40</|DSML| parameter>\n'
    '<|DSML| parameter name="path" string="true">wc-service-repair/src/main/java/x/impl</|DSML| parameter>\n'
    '<|DSML| parameter name="pattern" string="true">baseMapper.insert|insert(audit)|updateById</|DSML| parameter>\n'
    '</|DSML| invoke>\n'
    '</|DSML| calls>'
)


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class _ScriptedLLM:
    def __init__(self, scripts):
        self.scripts = scripts
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="", provider_id="", cancel_event=None,
                                     **kwargs):
        self.calls += 1
        script = self.scripts[min(self.calls - 1, len(self.scripts) - 1)]
        for evt in script:
            yield evt


def _pushed(ws, kind=None):
    items = [e for e in ws.sent if e.get("type") == "side_chat_delta"]
    if kind:
        items = [e for e in items if e.get("kind") == kind]
    return "".join(e.get("delta") or "" for e in items)


def test_pipe_dsml_detected_and_parsed():
    """截图同款半角竖线 DSML：判定为泄漏、截断点 0、参数完整还原。"""
    assert _is_unexecuted_toolcall_xml(SAMPLE) is True
    assert _leak_tag_start(SAMPLE) == 0
    parsed = _parse_xml_toolcalls(SAMPLE)
    assert len(parsed) == 1
    assert parsed[0]["complete"] is True
    assert parsed[0]["function"]["name"] == "grep"
    assert json.loads(parsed[0]["function"]["arguments"]) == {
        "include": "tmAuditServiceImpl.java",
        "limit": 40,
        "path": "wc-service-repair/src/main/java/x/impl",
        "pattern": "baseMapper.insert|insert(audit)|updateById",
    }


@pytest.mark.parametrize("text", [
    '<|DSML| calls><|DSML| invoke name="grep"></|DSML| invoke></|DSML| calls>',
    '<|DSML|calls><|DSML|invoke name="grep"></|DSML|invoke></|DSML|calls>',
    "\uff1c\uff5cDSML\uff5ctool_calls>",
    '<~DSML~tool_calls><~DSML~invoke name="grep"></~DSML~invoke></~DSML~tool_calls>',
    '<tool_calls><invoke name="file_read"></invoke></tool_calls>',
])
def test_leak_variants_detected(text):
    """半角竖线 / 全角竖线 / 波浪号 / calls 与 tool_calls 均判定为泄漏。"""
    assert _is_unexecuted_toolcall_xml(text) is True
    assert _leak_tag_start(text) == 0


@pytest.mark.parametrize("text", [
    "<div>HTML example</div>",
    "normal answer body",
    "DSML is a markup language; tool_calls is a field name",
])
def test_plain_text_not_leak(text):
    """普通正文与 HTML 示例不误判。"""
    assert _is_unexecuted_toolcall_xml(text) is False
    assert _leak_tag_start(text) is None
    assert _sanitize_unexecuted_toolcall(text) == text


def test_body_before_leak_is_kept():
    """正文 + 泄漏块：只保留标签前的正文。"""
    body = "先确认一下实现位置。\n\n" + SAMPLE
    assert _sanitize_unexecuted_toolcall(body) == "先确认一下实现位置。"


def test_partial_pipe_prefix_is_held():
    """未闭合的 <|DSML| 前缀需要悬停，避免残缺标签先流到前端。"""
    assert _leak_prefix_start("前文 <|") is not None
    assert _leak_prefix_start("前文 <|dsml") is not None
    assert _leak_prefix_start("前文 <|DSML|") is not None
    assert _leak_prefix_start("a < b") is None


def test_normalize_keeps_param_pipes():
    """归一化只剥离紧贴 < 的 DSML 前缀，参数值内的竖线原样保留。"""
    assert "<tool_calls>" in _normalize_leak_markup(SAMPLE)
    assert "insert(audit)|updateById" in _normalize_leak_markup(SAMPLE)


@pytest.mark.asyncio
async def test_side_chat_content_leak_not_pushed():
    """咨询正文命中泄漏：前端只收到标签前正文，返回值同样已净化。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([[("content", "先确认一下。\n"), ("content", SAMPLE)]])
    text, _reasoning, tool_calls = await side_chat.stream_side_chat(
        ws, "c-content", "r1", llm, [], 256, _CREDS)
    pushed = _pushed(ws, "content")
    assert "DSML" not in pushed and "invoke" not in pushed
    assert pushed.strip() == "先确认一下。"
    assert tool_calls == []
    assert _sanitize_unexecuted_toolcall(text) == "先确认一下。"


@pytest.mark.asyncio
async def test_side_chat_reasoning_leak_not_pushed():
    """咨询思考命中泄漏：思考通道只推标签前内容，正文照常推送。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([[
        ("reasoning", "先想想。\n"),
        ("reasoning", SAMPLE),
        ("content", "结论正文。"),
    ]])
    _text, reasoning, _tool_calls = await side_chat.stream_side_chat(
        ws, "c-reasoning", "r1", llm, [], 256, _CREDS)
    reasoning_pushed = _pushed(ws, "reasoning")
    assert "DSML" not in reasoning_pushed and "invoke" not in reasoning_pushed
    assert reasoning_pushed.strip() == "先想想。"
    assert _pushed(ws, "content") == "结论正文。"
    assert "DSML" in reasoning


@pytest.mark.asyncio
async def test_side_chat_sliced_pipe_prefix_not_pushed():
    """<| 与 DSML| 分片到达时也不泄漏到前端。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([[("reasoning", "前文"), ("reasoning", "<|"), ("reasoning", "DSML| calls>")]])
    await side_chat.stream_side_chat(ws, "c-slice", "r1", llm, [], 256, _CREDS)
    assert _pushed(ws, "reasoning") == "前文"


@pytest.mark.asyncio
async def test_side_chat_held_prefix_then_long_tail_still_detected():
    """悬停起点之后紧跟长正文：增量扫描仍能定位泄漏，不整段推出去。"""
    head = "说明内容" * 30
    ws = _FakeWs()
    llm = _ScriptedLLM([[
        ("content", head + "<|DSML|"),
        ("content", ' invoke name="grep">' + "y" * 120),
    ]])
    _text, _reasoning, _tool_calls = await side_chat.stream_side_chat(
        ws, "c-held", "r1", llm, [], 256, _CREDS)
    pushed = _pushed(ws, "content")
    assert "<|DSML" not in pushed
    assert pushed == head


@pytest.mark.asyncio
async def test_side_chat_reasoning_leak_retries_then_answers():
    """思考泄漏且工具关闭：注入提示重试一轮，最终给出正常正文。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([
        [("reasoning", SAMPLE), ("content", "我查一下")],
        [("content", "正常回答")],
    ])
    text, reasoning_chars = await side_chat.run_tool_loop(
        ws, "c-retry", "r1", llm, [{"role": "user", "content": "q"}],
        256, _CREDS, {}, None, tools_enabled=False)
    assert llm.calls == 2
    assert text == "正常回答"
    assert "DSML" not in _pushed(ws)
    assert reasoning_chars > 0


@pytest.mark.asyncio
async def test_side_chat_reasoning_leak_executes_recovered_call(monkeypatch):
    """工具开启时，思考里的文本工具调用被提取为真实执行，而不是当正文丢弃。"""
    calls = []

    async def _fake_tool_call(tool_call, conv_id, config, memory, workspace,
                              tools_enabled=False):
        calls.append(tool_call)
        return "grep 结果"

    monkeypatch.setattr(side_chat, "build_side_chat_tools", lambda config=None: [])
    monkeypatch.setattr(side_chat, "run_tool_call", _fake_tool_call)
    ws = _FakeWs()
    llm = _ScriptedLLM([
        [("reasoning", SAMPLE)],
        [("content", "检索结果如上。")],
    ])
    messages = [{"role": "user", "content": "q"}]
    text, _reasoning_chars = await side_chat.run_tool_loop(
        ws, "c-exec", "r1", llm, messages, 256, _CREDS, {}, None, tools_enabled=True)
    assert len(calls) == 1
    assert calls[0]["function"]["name"] == "grep"
    assert "baseMapper.insert" in calls[0]["function"]["arguments"]
    assert text == "检索结果如上。"
    assistant = [m for m in messages if m.get("role") == "assistant"]
    assert assistant and "DSML" not in (assistant[0].get("reasoning_content") or "")
    tool_messages = [m for m in messages if m.get("role") == "tool"]
    assert tool_messages and tool_messages[0]["content"] == "grep 结果"


@pytest.mark.asyncio
async def test_side_chat_leak_gives_up_with_clear_note():
    """持续泄漏超过重试上限：返回明确提示，不把原始 XML 交给用户。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([[("reasoning", SAMPLE)]])
    text, _reasoning_chars = await side_chat.run_tool_loop(
        ws, "c-giveup", "r1", llm, [{"role": "user", "content": "q"}],
        256, _CREDS, {}, None, tools_enabled=False)
    assert text == side_chat.SIDE_CHAT_LEAK_NOTE
    assert "DSML" not in _pushed(ws)
    assert llm.calls == side_chat.SIDE_CHAT_LEAK_RETRY + 1


@pytest.mark.asyncio
async def test_side_chat_normal_reply_untouched():
    """正常咨询回复不受防护影响，全部增量都推送。"""
    ws = _FakeWs()
    llm = _ScriptedLLM([[("reasoning", "思考中"), ("content", "你好，"), ("content", "这是正常回答。")]])
    text, _chars = await side_chat.run_tool_loop(
        ws, "c-normal", "r1", llm, [{"role": "user", "content": "q"}],
        256, _CREDS, {}, None, tools_enabled=False)
    assert text == "你好，这是正常回答。"
    assert _pushed(ws, "content") == "你好，这是正常回答。"
    assert _pushed(ws, "reasoning") == "思考中"
