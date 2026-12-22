# -*- coding: utf-8 -*-
"""command 工具双超时（总时长/静默）判定回归用例。

背景：此前 command 只有固定总时长超时——长任务（编译/下载/安装）总时长一到即被误杀，
卡死（无输出）任务却要等满总时长才断，且外层 asyncio.wait_for 取消后进程树成孤儿。
现改为：
- timeout：总时长上限，默认 1800（guards.command_timeout_s），仅兜底防无限运行；
- idle_timeout：静默超时，默认 120（guards.command_idle_timeout_s），连续无输出即判定卡死终止；
- 终止时带回已捕获的 partial 输出 + kill_reason，CancelledError 时先杀进程树。
"""
import asyncio
import os
import re
import subprocess
import tempfile
import time
from unittest import mock

from backend.core import context
from backend.tools.command_tools import CommandTool


def _run(coro):
    return asyncio.run(coro)


def _setup(guards=None):
    ws = tempfile.mkdtemp(prefix="dc_cmd_to_")
    context.workspace_var.set(ws)
    context.config_var.set({"guards": guards or {}})
    context.cancel_event_var.set(None)
    return ws


async def _exec(command, **kw):
    tool = CommandTool()
    with mock.patch(
        "backend.core.context.request_external_access",
        new=mock.AsyncMock(return_value=True),
    ):
        return await tool.execute(command, **kw)


def _pid_alive(pid):
    if os.name == "nt":
        p = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True)
        return str(pid).encode() in p.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _procs_by_cmdline(token):
    """Windows：按命令行关键字找 python 进程 pid 列表。"""
    script = (
        "Get-CimInstance Win32_Process | "
        f"Where-Object {{ $_.Name -match 'python|cmd' -and $_.CommandLine -like '*{token}*' }} | "
        "Select-Object -ExpandProperty ProcessId"
    )
    p = subprocess.run(
        ["powershell", "-NoProfile", "-Command", script],
        capture_output=True, text=True, timeout=60,
    )
    return [int(x) for x in p.stdout.split() if x.strip().isdigit()]


def test_idle_timeout_kills_silent_task_with_partial_output():
    _setup(guards={"command_stall_kill_s": 2})
    cmd = ("python -c \"import os,time; "
           "print('PID=%d MARKER_BEFORE_HANG' % os.getpid(), flush=True); time.sleep(300)\"")
    r = _run(_exec(cmd, timeout=60, idle_timeout=3))
    out = (r.data or {}).get("output", "")
    assert r.success is False, out
    assert "静默" in r.message and "卡死" in r.message, r.message
    assert (r.data or {}).get("kill_reason") == "idle_timeout"
    assert "MARKER_BEFORE_HANG" in out, "超时应带回已捕获的部分输出"
    m = re.search(r"PID=(\d+)", out)
    assert m, out
    pid = int(m.group(1))
    deadline = time.time() + 10
    while _pid_alive(pid) and time.time() < deadline:
        time.sleep(0.2)
    assert not _pid_alive(pid), f"静默超时后进程树未被终止 pid={pid}"


def test_continuous_output_survives_idle_timeout():
    _setup()
    cmd = ("python -c \"import time; "
           "[print(i, flush=True) or time.sleep(1) for i in range(5)]\"")
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=60, idle_timeout=2))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    assert elapsed >= 4.5, f"任务应完整跑满约 5s，实际 {elapsed:.1f}s（被静默超时误杀？）"
    assert "4" in out


def test_total_timeout_still_kills_continuous_task():
    _setup()
    cmd = ("python -c \"import time; "
           "[print(i, flush=True) or time.sleep(1) for i in range(60)]\"")
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=3, idle_timeout=30))
    elapsed = time.monotonic() - t0
    assert r.success is False
    assert (r.data or {}).get("kill_reason") == "total_timeout"
    assert "总时长" in r.message, r.message
    assert elapsed < 10, f"总时限应在约 3s 触发，实际 {elapsed:.1f}s"


def test_guards_defaults_apply_when_params_omitted():
    _setup(guards={"command_idle_timeout_s": 2, "command_stall_kill_s": 1})
    cmd = "python -c \"import time; time.sleep(60)\""
    t0 = time.monotonic()
    r = _run(_exec(cmd))
    elapsed = time.monotonic() - t0
    assert r.success is False
    assert (r.data or {}).get("kill_reason") == "idle_timeout"
    assert "2s" in r.message, r.message
    assert elapsed < 15, f"guards 默认静默 2s 应生效，实际 {elapsed:.1f}s"


def test_normal_command_still_works():
    _setup()
    r = _run(_exec("echo hello_idle_check"))
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    assert "hello_idle_check" in out


def test_external_cancel_kills_process_tree():
    """外层 asyncio.wait_for 取消（subtask 兜底）后进程树必须被清理，不留孤儿。"""
    _setup()
    token = f"dc_cancel_probe_{os.getpid()}_{int(time.time() * 1000)}"
    cmd = f"python -c \"import time; time.sleep(300)\" # {token}"

    async def go():
        tool = CommandTool()
        with mock.patch(
            "backend.core.context.request_external_access",
            new=mock.AsyncMock(return_value=True),
        ):
            task = asyncio.ensure_future(tool.execute(cmd, timeout=120, idle_timeout=120))
            await asyncio.sleep(3)
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    _run(go())
    if os.name != "nt":
        return
    deadline = time.time() + 15
    alive = _procs_by_cmdline(token)
    while alive and time.time() < deadline:
        time.sleep(0.5)
        alive = _procs_by_cmdline(token)
    assert not alive, f"外层取消后残留孤儿进程: {alive}"
