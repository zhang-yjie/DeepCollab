# -*- coding: utf-8 -*-
"""v3.84（2026-08-20）方案 B：子会话授权通道收敛（用户拍板）。

- 子会话 command 未获授权 → 直接失败注入 tool result（不挂起、不弹窗），
  子会话继续，由主模型基于失败结果决定是否 request_confirm + 带 authorization 重调；
- resume_subtask 挂起恢复通道整体摘除（注册表/工具列表/模块状态）；
- Windows 命令开关（/c /v /a-d）不再被误判为工作区外路径（08-20 实测
  dir /a-d /o-d logs 在工作区内被误拦，子会话只读命令反复被拒）。
"""
import asyncio
import json
import sys
import tempfile

from conftest import _CFG

sys.path.insert(0, ".")


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class ToolCallLLM:
    """第 1 次调用产出 command 工具调用（未授权命令），第 2 次产出收尾文本。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("tool_calls", [{
                "id": "call_unauth",
                "function": {"name": "command", "arguments": json.dumps({"command": "del tmp.txt"})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "任务已完成：命令未获授权，已改用文件工具完成。")
            yield ("usage", usage)


def _env(llm):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_subauth_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm, memory=mm,
        config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws, tmp


def test_readonly_command_windows_switches():
    """Windows 命令开关不误判越界；真越界路径仍拒绝。"""
    from backend.orchestration.assertion import is_readonly_command

    ws = "D:\\workspace\\app"
    assert is_readonly_command("dir /a-d /o-d logs", ws), "开关 + 工作区内相对路径应放行"
    assert is_readonly_command('find /c /v "" "D:\\workspace\\app\\logs\\backend.log"', ws), "开关 + 工作区内绝对路径应放行"
    assert is_readonly_command("dir /s /b", ws), "纯开关应放行"
    assert not is_readonly_command("dir /a-d /o-d D:\\secret", ws), "开关 + 真越界路径应拒绝"
    assert not is_readonly_command('find /c /v "" "D:\\secret\\file.txt"', ws), "开关 + 越界绝对路径应拒绝"
    assert not is_readonly_command("type D:\\secret\\x.txt", ws), "无开关真越界应拒绝"


def test_resume_subtask_removed():
    """resume_subtask 挂起恢复通道整体摘除。"""
    from types import SimpleNamespace

    from backend.orchestration.fsm import _tools_for_ctx
    from backend.tools import tool_registry

    import backend.tools.subtask_tool as st

    assert tool_registry.get("resume_subtask") is None, "注册表不应再有 resume_subtask"
    assert not hasattr(st, "_SUSPENDED_SUBTASKS"), "挂起状态表应删除"
    assert not hasattr(st, "ResumeSubtaskTool"), "恢复工具类应删除"
    names = {s["function"]["name"] for s in _tools_for_ctx(SimpleNamespace(config={}), role="main")}
    assert "resume_subtask" not in names, "main 工具列表不应再含 resume_subtask"


def test_command_precheck_failure_injects_error_not_suspend():
    """子会话 command 未获授权：失败注入 tool result、子会话继续完成，不挂起。"""
    from backend.tools.subtask_tool import SubtaskTool

    llm = ToolCallLLM()
    ws, tmp = _env(llm)
    tool = SubtaskTool()

    async def run():
        return await tool._stream_subtask(
            conv_id="main", task_id="t1", system_prompt="你是执行者。",
            goal="读日志文件", model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="none", max_tokens=1024,
            tools=None, allow_commands=None,
        )

    resp, usage, tool_events, reasoning, extension, end_reason = asyncio.run(run())
    assert llm.calls == 2, "预检失败后子会话应继续（第 2 次调用收尾），而不是挂起"
    assert resp, "子会话应正常产出收尾文本"
    cmd_events = [e for e in tool_events if e.get("name") == "command"]
    assert cmd_events and cmd_events[0]["success"] is False, "command 应记录为失败"
    assert cmd_events[0]["data"]["status"] == "blocked", "失败记录保留 blocked 标记供主模型决策"
    assert cmd_events[0]["data"]["authorization_request"]["path"] == "del tmp.txt"
    err_events = [e for e in ws.sent
                  if e.get("type") == "subtask_tool_event" and e.get("status") == "error"]
    assert err_events, "应发送工具失败事件"


def test_subtask_yolo_inherits_permission():
    """v3.75 方案A：yolo 模式下子会话 request_external_access 直接放行（不 blocked、不弹窗）。"""
    from backend.core.context import (
        config_var, parent_conv_id_var, request_external_access, ws_var,
    )

    async def run():
        cfg = json.loads(json.dumps(_CFG))
        cfg["permission_mode"] = "yolo"
        config_var.set(cfg)
        ws_var.set(FakeWs())
        parent_conv_id_var.set("main")
        from backend.orchestration.delegate import subtask_role_var
        tok = subtask_role_var.set("worker")
        try:
            ok = await request_external_access("file_read", "D:\\outside\\x.py")
            assert ok is True, "yolo 子会话应继承主模型权限直接放行"
            ok2 = await request_external_access("file_read", "D:\\outside\\y.py")
            assert ok2 is True, "未预授权路径也放行（yolo 免确认）"
        finally:
            subtask_role_var.reset(tok)
            parent_conv_id_var.set(None)

    asyncio.run(run())


def test_subtask_ask_still_blocked_without_auth():
    """v3.75 方案A 回归：非 yolo（ask）子会话外部路径仍 blocked + authorization_request。"""
    from backend.core.context import (
        config_var, parent_conv_id_var, request_external_access, subtask_authorization_var, ws_var,
    )

    async def run():
        cfg = json.loads(json.dumps(_CFG))
        cfg["permission_mode"] = "ask"
        config_var.set(cfg)
        ws_var.set(FakeWs())
        parent_conv_id_var.set("main")
        subtask_authorization_var.set(None)
        from backend.orchestration.delegate import subtask_role_var
        tok = subtask_role_var.set("worker")
        try:
            ok = await request_external_access("file_read", "D:\\outside\\x.py")
            assert ok is False, "ask 子会话无预授权应 blocked"
            auth = subtask_authorization_var.get()
            assert auth and auth["tool"] == "file_read" and auth["path"] == "D:\\outside\\x.py", \
                "应记录 authorization_request 供主模型 request_confirm"
        finally:
            subtask_role_var.reset(tok)
            subtask_authorization_var.set(None)
            parent_conv_id_var.set(None)

    asyncio.run(run())


def test_subtask_auth_passed_allows_external_file():
    """v3.75 方案B：主模型带 authorization 重调后，子会话文件工具外部路径放行。"""
    from backend.core.context import (
        config_var, parent_conv_id_var, request_external_access, subtask_authorization_var, ws_var,
    )

    async def run():
        cfg = json.loads(json.dumps(_CFG))
        cfg["permission_mode"] = "ask"
        config_var.set(cfg)
        ws_var.set(FakeWs())
        parent_conv_id_var.set("main")
        from backend.orchestration.delegate import subtask_role_var
        tok = subtask_role_var.set("worker")
        try:
            subtask_authorization_var.set({
                "approved": True, "tool": "file_read", "path": "D:\\outside\\x.py",
            })
            ok = await request_external_access("file_read", "D:\\outside\\x.py")
            assert ok is True, "匹配的预授权应放行"
            ok2 = await request_external_access("file_read", "D:\\outside\\other.py")
            assert ok2 is False, "不匹配路径仍 blocked"
        finally:
            subtask_role_var.reset(tok)
            subtask_authorization_var.set(None)
            parent_conv_id_var.set(None)

    asyncio.run(run())


def test_read_large_file_rejects_directory():
    """v3.75 方案B：read_large_file 对目录/不存在路径直接拒绝（不委派）。"""
    import os

    from backend.tools.semantic_tasks import ReadLargeFileTool

    async def run():
        tool = ReadLargeFileTool()
        r1 = await tool.execute(path=os.path.dirname(__file__))
        assert not r1.success and "文件" in r1.message, "目录应被前置校验拒绝（不委派）"
        r2 = await tool.execute(path=__file__ + ".no_such_dir_xyz")
        assert not r2.success and "文件" in r2.message, "不存在的路径应被前置校验拒绝"

    asyncio.run(run())


def test_call_tool_with_timeout_slow():
    """v3.85：单工具卡死 → 返回超时失败 ToolResult（子会话可继续），不是整体失败。"""
    from backend.tools.base import Tool, ToolResult
    from backend.tools.subtask_tool import _call_tool_with_timeout

    class SlowTool(Tool):
        name = "slow"

        async def execute(self, **kwargs):
            await asyncio.sleep(2)
            return ToolResult(success=True)

    async def run():
        r = await _call_tool_with_timeout(SlowTool(), "slow", {}, 0.2)
        assert not r.success
        assert "超时" in (r.message or "")

    asyncio.run(run())


def test_call_tool_with_timeout_fast():
    """v3.85：未超时正常返回工具结果。"""
    from backend.tools.base import Tool, ToolResult
    from backend.tools.subtask_tool import _call_tool_with_timeout

    class FastTool(Tool):
        name = "fast"

        async def execute(self, **kwargs):
            return ToolResult(success=True, message="ok")

    async def run():
        r = await _call_tool_with_timeout(FastTool(), "fast", {}, 5)
        assert r.success and r.message == "ok"

    asyncio.run(run())


def test_no_reasoning_pure_tool_round_not_cut():
    """400 免疫修复：纯工具轮（无 reasoning 事件且无正文）不掐断，照常执行工具继续收尾。"""
    from backend.tools.subtask_tool import SubtaskTool

    class NoReasonLLM:
        def __init__(self):
            self.calls = 0

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            self.calls += 1
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            if self.calls == 1:
                yield ("tool_calls", [{
                    "id": "call_r1",
                    "function": {"name": "command", "arguments": json.dumps({"command": "del tmp.txt"})},
                }])
                yield ("usage", usage)
            else:
                yield ("text", "任务完成：最终结果 JSON 信封。")
                yield ("usage", usage)

    llm = NoReasonLLM()
    ws, tmp = _env(llm)
    tool = SubtaskTool()

    async def run():
        return await tool._stream_subtask(
            conv_id="main", task_id="t9", system_prompt="你是执行者。",
            goal="读日志文件", model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="high", max_tokens=1024,
            tools=None, allow_commands=None,
        )

    resp, usage, tool_events, reasoning, extension, end_reason = asyncio.run(run())
    assert llm.calls == 2, "纯工具轮不应被 400 免疫掐断，应照常执行工具后进入下一轮"
    assert resp and "JSON 信封" in resp, "最终应产出收尾文本"
    assert not end_reason, "正常收尾不应有提前结束原因"
    cmd_events = [e for e in tool_events if e.get("name") == "command"]
    assert cmd_events, "第 1 轮 command 工具应被执行（记录事件）"


def test_no_reasoning_with_text_tool_round_not_cut():
    """400 免疫误掐实锤修复：工具轮 tool_calls 无 reasoning 事件但带正文（M5 第 5/6 轮
    「Now running step 1...」+ 工具调用被掐断 → 回传中间叙述无契约 JSON → invalid_output_contract）。
    修复后：有正文也不掐断，照常执行工具进入下一轮，最终轮无 tool_calls 正常收尾。"""
    from backend.tools.subtask_tool import SubtaskTool

    class TextToolLLM:
        def __init__(self):
            self.calls = 0

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            self.calls += 1
            usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
            if self.calls == 1:
                yield ("text", "Now verifying per-case results from the test XML reports.")
                yield ("tool_calls", [{
                    "id": "call_r1",
                    "function": {"name": "file_list", "arguments": json.dumps({})},
                }])
                yield ("usage", usage)
            else:
                yield ("text", '{"status":"completed","summary":"ok","cases":[]}')
                yield ("usage", usage)

    llm = TextToolLLM()
    ws, tmp = _env(llm)
    tool = SubtaskTool()

    async def run():
        return await tool._stream_subtask(
            conv_id="main", task_id="t10", system_prompt="你是执行者。",
            goal="读日志文件", model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="high", max_tokens=1024,
            tools=None, allow_commands=None,
        )

    resp, usage, tool_events, reasoning, extension, end_reason = asyncio.run(run())
    assert llm.calls == 2, "正文+tool_calls 轮不应被 400 免疫掐断：照常执行工具后进入下一轮"
    assert resp and "completed" in resp, "最终轮应正常产出收尾文本（含契约 JSON）"
    assert not end_reason, "正常收尾不应有提前结束原因"
    fe = [e for e in tool_events if e.get("name") == "file_list"]
    assert fe, "第 1 轮 file_list 工具应被执行（记录事件）"


def test_iter_exhausted_sets_end_reason(monkeypatch):
    """循环耗尽仍无正文：强制收尾返回兜底延期申请（reason 含「轮数」），不再无声结束。

    v3.85 后轮数耗尽统一走 _finalize_on_budget_exhausted：模型未返回有效状态报告时
    兜底生成 status=running 的延期申请，end_reason 留空（原「工具轮数达上限」分支为死代码）。"""
    from backend.tools.subtask_tool import SubtaskTool

    class LoopLLM:
        def __init__(self):
            self.calls = 0

        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            self.calls += 1
            yield ("reasoning", "思考中")
            yield ("tool_calls", [{
                "id": f"call_{self.calls}",
                "function": {"name": "file_list", "arguments": "{}"},
            }])
            yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})

    _guards = _CFG.setdefault("guards", {})
    monkeypatch.setitem(_guards, "subtask_max_tool_iters", 2)
    llm = LoopLLM()
    ws, tmp = _env(llm)
    tool = SubtaskTool()

    async def run():
        return await tool._stream_subtask(
            conv_id="main", task_id="t10", system_prompt="你是执行者。",
            goal="列出文件", model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="high", max_tokens=1024,
            tools=None, allow_commands=None,
        )

    resp, usage, tool_events, reasoning, extension, end_reason = asyncio.run(run())
    assert not resp
    assert extension and extension.get("status") == "running"
    assert "轮数" in (extension.get("reason") or "")
