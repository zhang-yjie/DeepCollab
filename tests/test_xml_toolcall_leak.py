# -*- coding: utf-8 -*-
"""v3.52 XML 泄漏容错解析用例（2026-08-12 事故修复：无疾而终）。

事故背景：DeepSeek 思考模式偶发以正文 XML 输出工具调用且 XML 未闭合，
_parse_xml_toolcalls 要求严格闭合 → 提取 0 个 → 静默净化 → 工具未执行、
turn 直接 done（会话"无疾而终"）。v3.52 修复：
1. 未闭合 XML 容错提取（值延伸到文本末尾），标记 complete=False；
2. 调用方对不完整候选不直接执行（命令可能半截），回显提示模型重发；
3. 连续泄漏 ≥2 轮注入硬提示要求结构化 tool_calls。
本文件覆盖解析/判定/净化纯函数（主循环回显逻辑见 role_runner 集成）。
"""
import json

from backend.orchestration.role_runner import (
    _is_unexecuted_toolcall_xml,
    _parse_xml_toolcalls,
    _sanitize_unexecuted_toolcall,
)


def _args(tc):
    return json.loads(tc["function"]["arguments"])




def test_closed_xml_extracts_complete():
    text = """前言

<tool_calls>
<invoke name="command">
<parameter name="command" string="true">curl -sI -o NUL -w "%{http_code}" "https://ghfast.top/x" & curl -sI "https://gh-proxy.com/x"</parameter>
<parameter name="timeout" string="false">60</parameter>
</invoke>
</tool_calls>"""
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is True
    a = _args(tcs[0])
    assert a["timeout"] == 60
    assert "ghfast.top" in a["command"]


def test_closed_xml_missing_toolcalls_close_is_complete():
    
    text = """<tool_calls>
<invoke name="command">
<parameter name="command" string="true">echo hi</parameter>
<parameter name="timeout" string="false">60</parameter>
</invoke>"""
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is True




def test_unclosed_xml_truncated_mid_command_marks_incomplete():
    
    text = """分开单个测试，结果写文件避免输出丢失：

<tool_calls>
<invoke name="command">
<parameter name="command" string="true">curl -sI --max-time 15 -o NUL -w "%{http_code}" "https://ghfast.top/https://gi"""
    assert _is_unexecuted_toolcall_xml(text) is True
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is False
    
    assert _args(tcs[0])["command"].startswith("curl -sI")
    assert "https://gi" in _args(tcs[0])["command"]


def test_unclosed_invoke_with_closed_params_marks_incomplete():
    
    text = """<tool_calls>
<invoke name="command">
<parameter name="command" string="true">curl -sI -o NUL -w "%{http_code}" "https://ghfast.top/x"</parameter>
<parameter name="timeout" string="false">60</parameter>
"""
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is False
    assert _args(tcs[0])["timeout"] == 60  


def test_mixed_closed_and_unclosed_invokes():
    text = """<tool_calls>
<invoke name="file_read">
<parameter name="path" string="true">D:\\a.txt</parameter>
</invoke>
<invoke name="command">
<parameter name="command" string="true">curl -sI "https://ghproxy.cn/https://gi"""
    tcs = _parse_xml_toolcalls(text)
    assert [t["complete"] for t in tcs] == [True, False]
    assert [t["function"]["name"] for t in tcs] == ["file_read", "command"]




def test_dsml_variant_extracts():
    text = """<~DSML~tool_calls>
<~DSML~invoke name="command">
<~DSML~parameter name="command" string="true">echo hello</~DSML~parameter>
</~DSML~invoke>
</~DSML~tool_calls>"""
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is True
    assert _args(tcs[0])["command"] == "echo hello"




def test_plain_text_no_leak():
    assert _is_unexecuted_toolcall_xml("普通回复文本，没有工具调用") is False
    assert _parse_xml_toolcalls("普通回复文本") == []


# ---- v3.88: Qwen 风格方言（<tool_call>/<function=...>/<parameter=...>）----


def test_qwen_style_fn_eq_extracts_complete():
    text = (
        "<tool_call>\n"
        "<function=command>\n"
        '<<parameter=command>cd /d E:\\soft\\m && gradlew.bat testDebugUnitTest --tests "com.perry.assistant.data.NoteFactDaoTest" 2>&1</parameter>\n'
        "<parameter=timeout>300</parameter>\n"
        "</function>\n"
        "</tool_call>"
    )
    assert _is_unexecuted_toolcall_xml(text) is True
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is True
    assert tcs[0]["function"]["name"] == "command"
    a = _args(tcs[0])
    assert a["timeout"] == 300
    assert "gradlew.bat" in a["command"]


def test_qwen_style_singular_tool_call_detected():
    assert _is_unexecuted_toolcall_xml("<tool_call>") is True
    assert _is_unexecuted_toolcall_xml("<tool_call>\n<function=command>") is True
    assert _is_unexecuted_toolcall_xml("<parameter=timeout>300</parameter>") is True


def test_qwen_style_unclosed_marks_incomplete():
    text = "<tool_call>\n<function=command>\n<parameter=command>echo hello"
    assert _is_unexecuted_toolcall_xml(text) is True
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is False
    assert _args(tcs[0])["command"] == "echo hello"


def test_qwen_style_sanitize_keeps_prefix():
    text = "结论：已定位。\n<tool_call>\n<function=command>"
    assert _sanitize_unexecuted_toolcall(text) == "结论：已定位。"


def test_qwen_style_no_false_positive():
    assert _is_unexecuted_toolcall_xml("请实现 <function> 回调") is False
    assert _is_unexecuted_toolcall_xml("示例 <parameter> 标签说明") is False
    assert _parse_xml_toolcalls("请实现 <function> 回调") == []


def test_sanitize_keeps_prefix():
    text = "分开单个测试，结果写文件避免输出丢失：\n\n<tool_calls>\n<invoke name=\"command\">"
    assert _sanitize_unexecuted_toolcall(text) == "分开单个测试，结果写文件避免输出丢失："




def test_bare_invoke_detected_as_leak():
    text = "前言\n\n<invoke name=\"command\">\n<parameter name=\"command\" string=\"true\">dir D:\\soft /a</parameter>\n</invoke>"
    assert _is_unexecuted_toolcall_xml(text) is True
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["function"]["name"] == "command"
    assert tcs[0]["complete"] is True  


def test_bare_invoke_unclosed_marks_incomplete():
    text = "前言\n\n<invoke name=\"command\">\n<parameter name=\"command\" string=\"true\">curl -sI \"https://ghproxy.cn/https://gi"
    assert _is_unexecuted_toolcall_xml(text) is True
    tcs = _parse_xml_toolcalls(text)
    assert len(tcs) == 1
    assert tcs[0]["complete"] is False


def test_bare_invoke_sanitize_truncates():
    text = "结论：下载失败\n<invoke name=\"command\">\n<parameter name=\"command\" string=\"true\">echo hi</parameter>\n</invoke>"
    assert _sanitize_unexecuted_toolcall(text) == "结论：下载失败"






import asyncio
import os
import sys
import tempfile

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG2 = {
    "guards": {"max_tool_iters": 25, "max_tool_input_tokens": 500000},
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "expert": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "inspector": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{"id": "deepseek", "api_key": "sk-test", "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions"}],
}


class _FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)

    async def receive_json(self):
        await asyncio.sleep(3600)


class _LeakThenRecoverLLM:
    """序列化响应：第 1 次 = 思考正常 + 正文泄漏 XML（v3.61 放宽场景，v3.54 漏网）；
    第 2 次 = 恢复结构化 tool_calls（file_read）；之后正常正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("reasoning_start", None)
            yield ("reasoning", "I need to check the file first.")  
            yield ("reasoning_end", None)
            yield ("content", (
                '先读文件确认内容。\n<tool_calls>\n'
                '<invoke name="file_read">\n<parameter name="path" string="true">x.py</parameter>\n'
                '</invoke>\n</tool_calls>'
            ))
            yield ("usage", usage)
        elif self.calls == 2:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c1", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
            yield ("usage", usage)
        else:
            yield ("content", "文件内容已确认。")
            yield ("usage", usage)


class _AlwaysLeakLLM:
    """每次调用都输出泄漏 XML（无 reasoning）→ 两次重试 + 回显补轮全失败 → 净化收尾。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        yield ("content", '<tool_calls>\n<invoke name="file_read">\n<parameter name="path" string="true">x.py</parameter>\n</invoke>\n</tool_calls>')
        yield ("usage", usage)


def _leak_env(tmp, llm):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=_CFG2,
        conv_id="c-leak", user_message="读一下 x.py", workspace=tmp,
    )
    state = PipelineState(conv_id="c-leak")
    return state, ctx, ws


@pytest.mark.asyncio
async def test_leak_with_reasoning_auto_retries_and_recovers(tmp_path):
    """v3.61：思考正常 + 正文泄漏 XML → 自动重试（不再要求"思考空"）→
    重试恢复结构化 tool_calls → 工具执行成功。"""
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn

    llm = _LeakThenRecoverLLM()
    state, ctx, ws = _leak_env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(
        state, ctx, rc,
        [{"role": "user", "content": "读一下 x.py"}],
        [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}],
    )
    assert llm.calls >= 2, f"泄漏后应自动重试，实际调用 {llm.calls} 次"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event" and e.get("name") == "file_read"]
    assert tool_events, "重试恢复的结构化 tool_calls 应执行 file_read"
    assert any(e.get("status") in ("done", "error") for e in tool_events), "file_read 应有执行结果"
    assert "未执行的工具调用" not in (result.get("text") or ""), "恢复成功不应出现 fallback 文案"


@pytest.mark.asyncio
async def test_leak_all_retries_fail_raises_protocol_error(tmp_path):
    """v3.6x：两次自动重试 + 回显补轮全失败 → 抛 ToolProtocolError（不再净化收尾，交由上层自动续跑）。"""
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import ToolProtocolError, run_role_turn

    llm = _AlwaysLeakLLM()
    state, ctx, ws = _leak_env(str(tmp_path), llm)
    rc = build_role_context("main", ctx, effort="high")
    with pytest.raises(ToolProtocolError):
        await run_role_turn(
            state, ctx, rc,
            [{"role": "user", "content": "读一下 x.py"}],
            [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}],
        )
    assert llm.calls >= 2, "泄漏后应发生自动重试"


class _LimitThenLeakLLM:
    """工具轮数超限场景：前 2 轮正常调工具（max_tool_iters=2 打满），第 3 轮
    （无工具收尾轮）泄漏 XML，第 4 轮（关思考重试，带工具）恢复 file_read，
    之后正常正文。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls <= 2:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": f"c{self.calls}", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
        elif self.calls == 3:
            yield ("content", (
                '写个结果文件。\n<tool_calls>\n'
                '<invoke name="file_read">\n<parameter name="path" string="true">x.py</parameter>\n'
                '</invoke>\n</tool_calls>'
            ))
        elif self.calls == 4:
            
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "c4", "type": "function",
                "function": {"name": "file_read", "arguments": '{"path": "x.py"}'},
            }])
        else:
            yield ("content", "读完了。")
        yield ("usage", usage)


@pytest.mark.asyncio
async def test_close_round_leak_retries_and_recovers(tmp_path):
    """v3.61：工具轮数超限 → 无工具收尾轮泄漏 → 关思考带工具重试一次 → 恢复执行。"""
    from backend.orchestration.fsm import build_role_context
    from backend.orchestration.role_runner import run_role_turn
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    cfg = dict(_CFG2)
    cfg["guards"] = {"max_tool_iters": 2, "max_tool_input_tokens": 500000}
    mm = MemoryManager(data_dir=str(tmp_path))
    st = PipelineStore(mm.conn, mm.conn_lock)
    ws = _FakeWs()
    llm = _LimitThenLeakLLM()
    ctx = FsmContext(
        websocket=ws, memory=mm, llm_manager=llm, config=cfg,
        conv_id="c-close", user_message="读一下 x.py", workspace=str(tmp_path),
    )
    state = PipelineState(conv_id="c-close")
    rc = build_role_context("main", ctx, effort="high")
    result = await run_role_turn(
        state, ctx, rc,
        [{"role": "user", "content": "读一下 x.py"}],
        [{"type": "function", "function": {"name": "file_read", "description": "读文件"}}],
    )
    assert llm.calls >= 4, f"轮数超限后泄漏应触发关思考重试，实际调用 {llm.calls} 次"
    tool_events = [e for e in ws.sent if e.get("type") == "tool_event" and e.get("name") == "file_read"]
    assert len(tool_events) >= 3, f"重试恢复的 file_read 应执行（含前两轮），实际: {len(tool_events)}"
    assert "未执行的工具调用" not in (result.get("text") or ""), "重试成功不应出现 fallback 文案"
