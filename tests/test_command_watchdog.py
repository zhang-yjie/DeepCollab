# -*- coding: utf-8 -*-
"""command 看门狗回归用例：stdin 接管、软告警、强制上限、执行期心跳。

背景（生产反馈「命令长时间没响应，以为卡住了」）：
- 子进程继承宿主永不 EOF 的 stdin，python 解释器启动阶段读 stdin 即永久等待，
  整条命令一行输出都不吐（实测 60s 零输出），现改为 stdin=DEVNULL 并注入
  PYTHONUNBUFFERED=1；
- 旧停滞判定与「距上次输出已满窗口」取与，长任务零输出会被 60s 一刀切误杀；
  现改为软判据先告警（前端可见）、疑似状态持续满 command_stall_kill_s 才终止；
- timeout=0 曾等于「不限」，是唯一没有监管的等待；现一律回落到配置上限并受
  硬顶约束；
- 执行期每 command_progress_interval_s 推 tool_progress（已运行/最后输出/行数/
  告警），前端据此显示「最近输出 Ns 前」，不再只能看到无信息量的计时。
"""
import asyncio
import sys
import tempfile
import time
from unittest import mock

from backend.core import context
from backend.tools.command_tools import CommandTool


def _run(coro):
    return asyncio.run(coro)


def _setup(guards=None, ws=None):
    ws = ws or tempfile.mkdtemp(prefix="dc_cmd_wd_")
    context.workspace_var.set(ws)
    context.config_var.set({"guards": guards or {}})
    context.cancel_event_var.set(None)
    context.ws_var.set(None)
    return ws


async def _exec(command, **kw):
    tool = CommandTool()
    with mock.patch(
        "backend.core.context.request_external_access",
        new=mock.AsyncMock(return_value=True),
    ):
        return await tool.execute(command, **kw)


def test_stdin_taken_over_no_silent_hang():
    """python -c print 不再因继承 stdin 而永久等待（旧实现 60s 零输出）。"""
    _setup()
    t0 = time.monotonic()
    r = _run(_exec('python -c "print(1)"', timeout=20, idle_timeout=15))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, f"{r.message} / {out}"
    assert elapsed < 10, f"python -c 应瞬间返回，实际 {elapsed:.1f}s"
    assert "1" in out


def test_stdin_is_eof_source():
    """子进程 stdin 是 EOF 源（DEVNULL），read(0) 立即返回空而不是阻塞。"""
    _setup()
    t0 = time.monotonic()
    r = _run(_exec('python -c "import os; print(repr(os.read(0, 10)))"',
                   timeout=20, idle_timeout=15))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, f"{r.message} / {out}"
    assert "b''" in out, out
    assert elapsed < 10, f"stdin 读应立即 EOF，实际 {elapsed:.1f}s"


def test_slow_output_warns_but_does_not_kill():
    """stall_kill_s=0：低速输出只告警不终止，任务正常跑完。"""
    _setup(guards={"command_stall_kill_s": 0,
                   "command_stagnant_window_s": 1,
                   "command_stagnant_min_lines": 10,
                   "command_stagnant_min_bytes": 4096})
    cmd = ('python -c "import time; '
           '[print(i, flush=True) or time.sleep(0.5) for i in range(6)]"')
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=30))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, f"{r.message} / {out}"
    assert elapsed >= 2.5, f"任务应完整跑完约 3s，实际 {elapsed:.1f}s（被软判据误杀？）"
    assert "5" in out


def test_timeout_zero_falls_back_to_configured_cap():
    """timeout=0 不再等于不限：按 guards.command_timeout_s 终止。"""
    _setup(guards={"command_timeout_s": 2, "command_stall_kill_s": 0})
    cmd = 'python -c "import time; print(1, flush=True); time.sleep(99)"'
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=0))
    elapsed = time.monotonic() - t0
    assert r.success is False
    assert (r.data or {}).get("kill_reason") == "total_timeout", r.message
    assert elapsed < 15, f"配置上限 2s 应生效，实际 {elapsed:.1f}s"


def test_timeout_capped_by_hard_max():
    """模型传的超大总时长被 command_timeout_hard_max_s 截断。"""
    _setup(guards={"command_timeout_hard_max_s": 3, "command_stall_kill_s": 0})
    cmd = 'python -c "import time; print(1, flush=True); time.sleep(99)"'
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=99999))
    elapsed = time.monotonic() - t0
    assert r.success is False
    assert (r.data or {}).get("kill_reason") == "total_timeout", r.message
    assert elapsed < 15, f"硬顶 3s 应生效，实际 {elapsed:.1f}s"


def test_progress_heartbeat_emitted_during_execution():
    """执行期推 tool_progress，携带已运行/最后输出/行数与 tool_call_id。"""
    _setup(guards={"command_progress_interval_s": 1})
    context.ws_var.set(object())
    events = []

    async def fake_emit(ws, payload, conv_id=None):
        events.append(dict(payload))

    cmd = 'python -c "import time; print(1, flush=True); time.sleep(2.5)"'
    with mock.patch("backend.orchestration.emit.emit", new=fake_emit):
        r = _run(_exec(cmd, timeout=30, __conv_id__="conv_wd",
                       __tool_call_id__="tc_wd"))
    hb = [e for e in events if e.get("type") == "tool_progress"]
    assert r.success is True, r.message
    assert hb, "执行期应至少推送一次 tool_progress"
    first = hb[0]
    assert first["conversation_id"] == "conv_wd"
    assert first["tool_call_id"] == "tc_wd"
    assert first["name"] == "command"
    assert first["elapsed_s"] >= 0
    assert first["last_output_ago_s"] >= 0
    assert first["lines"] >= 1
    assert first["warn"] == ""


def test_progress_disabled_without_ws():
    """无 ws（后台/测试场景）不推心跳，不影响命令执行。"""
    _setup(guards={"command_progress_interval_s": 1})
    events = []

    async def fake_emit(ws, payload, conv_id=None):
        events.append(dict(payload))

    cmd = 'python -c "print(7, flush=True)"'
    with mock.patch("backend.orchestration.emit.emit", new=fake_emit):
        r = _run(_exec(cmd, timeout=20))
    assert r.success is True, r.message
    assert [e for e in events if e.get("type") == "tool_progress"] == []
