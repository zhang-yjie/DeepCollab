# -*- coding: utf-8 -*-
"""command 工具 Windows 引号传递回归用例（v3.52，2026-08-12 事故修复）。

事故：create_subprocess_exec(cmd, /c, command) 经 list2cmdline 把含空格命令
整体包引号传递，cmd /c 引号规则导致参数内字面引号原样传给程序——curl 收到
`"https://..."`（首字符引号）→ URL malformed 退出码 3；`-w "%{http_code}"`
输出带引号 `"000"`。修复：统一 create_subprocess_shell（Windows 上 =
COMSPEC /c <command> 原样拼接），引号按 cmd 常规规则解析（剥离引号、保护空格）。
本文件验证：引号参数剥离 + 带引号空格路径正常。
"""
import asyncio
import os
import tempfile
from unittest import mock

from backend.core import context
from backend.tools.command_tools import CommandTool


def _run(coro):
    return asyncio.run(coro)


def _setup():
    ws = tempfile.mkdtemp(prefix="dc_cmd_quote_")
    context.workspace_var.set(ws)
    context.config_var.set({})
    context.cancel_event_var.set(None)
    return ws


def test_command_tool_strips_quotes_like_normal_cmd():
    """修复后引号按 cmd 常规语义剥离：参数不带字面引号（回归「退出码 3」事故）。"""
    ws = _setup()
    probe = os.path.join(ws, "args_probe.py")
    with open(probe, "w", encoding="utf-8") as f:
        f.write("import sys\nprint(repr(sys.argv[1:]))\n")
    tool = CommandTool()

    async def go():
        with mock.patch(
            "backend.core.context.request_external_access",
            new=mock.AsyncMock(return_value=True),
        ):
            return await tool.execute(
                'python "{}" curl -sIL -o NUL -w "%{{http_code}}" '
                '"https://ghproxy.cn/x"'.format(probe),
                timeout=30,
            )

    r = _run(go())
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    assert "'%{http_code}'" in out, out        
    assert "'https://ghproxy.cn/x'" in out, out  


def test_command_tool_quoted_space_path_still_works():
    """带引号空格路径仍正常（cmd 引号保护空格语义不回归）。"""
    ws = _setup()
    tool = CommandTool()

    async def go():
        with mock.patch(
            "backend.core.context.request_external_access",
            new=mock.AsyncMock(return_value=True),
        ):
            return await tool.execute('dir "C:\\Program Files" /b', timeout=30)

    r = _run(go())
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    
    assert any(name in out for name in ("Adobe", "Common Files", "Docker")), out
