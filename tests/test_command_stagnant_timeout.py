# -*- coding: utf-8 -*-
"""command 工具「进展停滞」判定回归用例。

背景：idle_timeout 只防「完全无输出」的卡死；Gradle 编译/依赖解析等任务持续
少量输出时 idle 永不触发，只能等总时长兜底（最坏 1800s）。本用例验证：
- 停滞检测：滑动窗口（stagnant_window_s）内输出行数与字节数均低于阈值
  （stagnant_min_lines / stagnant_min_bytes）→ 判定任务停滞，终止并带回
  kill_reason=stagnant_timeout 与已捕获的部分输出；
- 窗口/行数/字节三阈值任一为 0 → 停滞检测整级关闭；
- 输出速率正常时不误判。
"""
import asyncio
import tempfile
import time
from unittest import mock

from backend.core import context
from backend.tools.command_tools import CommandTool


def _run(coro):
    return asyncio.run(coro)


def _setup(guards=None):
    ws = tempfile.mkdtemp(prefix="dc_cmd_stg_")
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


def test_stagnant_output_kills_trickle_task_with_partial_output():
    """每 ~0.7s 一行（窗口 2s 内 <10 行且 <4096 字节）→ 停滞终止，idle/总时长均不触发。"""
    _setup(guards={"command_stall_kill_s": 2, "command_progress_interval_s": 1})
    context.ws_var.set(object())
    events = []

    async def fake_emit(ws, payload, conv_id=None):
        events.append(dict(payload))

    cmd = (
        "python -c \"import os,time; "
        "print('PID=%d MARKER_TRICKLE' % os.getpid(), flush=True); "
        "time.sleep(0.7); print('tick2', flush=True); time.sleep(99)\""
    )
    t0 = time.monotonic()
    with mock.patch("backend.orchestration.emit.emit", new=fake_emit):
        r = _run(_exec(cmd, timeout=60, idle_timeout=30,
                       stagnant_window_s=2, stagnant_min_lines=10,
                       stagnant_min_bytes=4096,
                       __conv_id__="conv_stg", __tool_call_id__="tc_stg"))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is False, out
    assert (r.data or {}).get("kill_reason") == "stagnant_timeout", r.message
    assert "停滞" in r.message, r.message
    assert "MARKER_TRICKLE" in out, "超时应带回已捕获的部分输出"
    assert elapsed < 15, f"停滞判定应在窗口填满后触发，实际 {elapsed:.1f}s"
    # 先告警不立即终止：执行期心跳必须带 warn=stagnant，且告警出现后仍继续等到
    # stall_kill_s(2s) 宽限期结束才终止（elapsed >= 窗口 + 宽限期）。
    warns = [e for e in events
             if e.get("type") == "tool_progress" and e.get("warn")]
    assert warns, f"停滞期间应推送带告警的心跳，实际事件={events}"
    first = warns[0]
    assert first["warn"] == "stagnant", first
    assert first["tool_call_id"] == "tc_stg", first
    assert first["stall_kill_s"] == 2, first
    assert elapsed >= 3.5, (
        f"告警后应再宽限 2s 才终止，实际 {elapsed:.1f}s（是否一到窗口就杀？）")


def test_normal_output_rate_not_stagnant():
    """高频输出（0.05s 一行）不判停滞，任务正常跑完。"""
    _setup()
    cmd = (
        "python -c \"import time; "
        "[print(i, flush=True) or time.sleep(0.05) for i in range(30)]\""
    )
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=30, idle_timeout=10,
                   stagnant_window_s=1, stagnant_min_lines=10,
                   stagnant_min_bytes=4096))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    assert elapsed >= 1.0, f"任务应完整跑完约 1.5s，实际 {elapsed:.2f}s（被停滞误杀？）"
    assert "29" in out


def test_stagnant_disabled_when_window_zero():
    """stagnant_window_s=0 整级关闭：慢输出任务正常完成。"""
    _setup()
    cmd = (
        "python -c \"import time; "
        "[print(i, flush=True) or time.sleep(0.8) for i in range(3)]\""
    )
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=30, idle_timeout=10, stagnant_window_s=0))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is True, out
    assert elapsed >= 1.6, f"关闭停滞后任务应跑完约 2.4s，实际 {elapsed:.2f}s"
    assert "2" in out


def test_guards_defaults_apply_stagnant():
    """省略工具参数时采用 guards（command_stagnant_*）配置值。"""
    _setup(guards={
        "command_stagnant_window_s": 2,
        "command_stagnant_min_lines": 10,
        "command_stagnant_min_bytes": 4096,
        "command_idle_timeout_s": 30,
        "command_stall_kill_s": 2,
    })
    cmd = (
        "python -c \"import os,time; "
        "print('PID=%d GUARDS_STAG' % os.getpid(), flush=True); time.sleep(99)\""
    )
    t0 = time.monotonic()
    r = _run(_exec(cmd, timeout=60))
    elapsed = time.monotonic() - t0
    out = (r.data or {}).get("output", "")
    assert r.success is False, out
    assert (r.data or {}).get("kill_reason") == "stagnant_timeout", r.message
    assert "GUARDS_STAG" in out
    assert elapsed < 15, f"guards 停滞默认 2s 应生效，实际 {elapsed:.1f}s"
