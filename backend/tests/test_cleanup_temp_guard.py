"""cleanup_temp 不阻塞事件循环、超时兜底与工具执行通用超时。"""

from __future__ import annotations

import asyncio
import json
import os
import time

import pytest

from backend.core import temp_manifest as T
from backend.orchestration import role_runner as R
from backend.tools import cleanup_tools as C
from backend.tools.base import ToolResult


@pytest.fixture(autouse=True)
def _reset_cleanup_state():
    C._cleanup_inflight = False
    C._cleanup_timeout_streak = 0
    yield
    C._cleanup_inflight = False
    C._cleanup_timeout_streak = 0


def _run(coro):
    return asyncio.run(coro)


def test_cleanup_runs_off_event_loop(monkeypatch):
    ticks = {"n": 0}

    def _slow(**kwargs):
        time.sleep(0.3)
        return {"deleted": [], "failed": [], "kept": {}}

    monkeypatch.setattr(T, "auto_cleanup", _slow)

    async def scenario():
        stop = False

        async def ticker():
            while not stop:
                ticks["n"] += 1
                await asyncio.sleep(0.01)

        task = asyncio.create_task(ticker())
        try:
            return await C.CleanupTempTool().execute(dry_run=True)
        finally:
            stop = True
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    res = _run(scenario())
    assert res.success is True
    assert ticks["n"] > 5


def test_cleanup_timeout_returns_failure(monkeypatch):
    def _hang(**kwargs):
        time.sleep(0.3)
        return {"deleted": [], "failed": [], "kept": {}}

    monkeypatch.setattr(T, "auto_cleanup", _hang)
    res = _run(C.CleanupTempTool().execute(
        dry_run=True, __config__={"guards": {"cleanup_temp_timeout_s": 0.05}}))
    assert res.success is False
    assert "超时" in res.message
    assert C._cleanup_timeout_streak == 1


def test_cleanup_rejects_concurrent_call(monkeypatch):
    called = {"n": 0}

    def _spy(**kwargs):
        called["n"] += 1
        return {"deleted": [], "failed": [], "kept": {}}

    monkeypatch.setattr(T, "auto_cleanup", _spy)
    C._cleanup_inflight = True
    res = _run(C.CleanupTempTool().execute(dry_run=True))
    assert res.success is False
    assert "上一次" in res.message
    assert called["n"] == 0


def test_cleanup_stops_after_timeout_streak(monkeypatch):
    called = {"n": 0}

    def _spy(**kwargs):
        called["n"] += 1
        return {"deleted": [], "failed": [], "kept": {}}

    monkeypatch.setattr(T, "auto_cleanup", _spy)
    C._cleanup_timeout_streak = C.CLEANUP_TIMEOUT_STREAK_LIMIT
    res = _run(C.CleanupTempTool().execute(dry_run=True))
    assert res.success is False
    assert "连续" in res.message
    assert called["n"] == 0


def test_cleanup_success_resets_timeout_streak(monkeypatch):
    monkeypatch.setattr(T, "auto_cleanup",
                        lambda **kwargs: {"deleted": [], "failed": [], "kept": {}})
    C._cleanup_timeout_streak = 1
    res = _run(C.CleanupTempTool().execute(dry_run=True))
    assert res.success is True
    assert C._cleanup_timeout_streak == 0


def test_cleanup_timeout_config_bounds():
    assert C._cleanup_timeout_s({}) == C.CLEANUP_TIMEOUT_DEFAULT_S
    assert C._cleanup_timeout_s({"guards": {"cleanup_temp_timeout_s": 30}}) == 30
    assert C._cleanup_timeout_s({"guards": {"cleanup_temp_timeout_s": -1}}) == \
        C.CLEANUP_TIMEOUT_DEFAULT_S
    assert C._cleanup_timeout_s({"guards": {"cleanup_temp_timeout_s": 99999}}) == \
        C.CLEANUP_TIMEOUT_MAX_S


def test_auto_cleanup_logs_phases(tmp_path, monkeypatch, caplog):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setattr(T, "get_data_dir", lambda: str(data_dir))
    ws = tmp_path / "ws"
    temp_dir = ws / ".deepcollab" / "temp"
    temp_dir.mkdir(parents=True)
    junk = temp_dir / "tmp_old.py"
    junk.write_text("x", encoding="utf-8")
    old = time.time() - 3 * 24 * 3600
    os.utime(junk, (old, old))
    manifest = data_dir / "temp_manifest" / "c1.jsonl"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text(json.dumps({
        "path": str(junk), "kind": T.KIND_TEMP, "tool": "command",
        "conv_id": "c1", "workspace": str(ws), "turn": None,
        "ts": old, "boot_id": "test",
    }, ensure_ascii=False) + "\n", encoding="utf-8")

    with caplog.at_level("INFO", logger="backend.core.temp_manifest"):
        res = T.auto_cleanup(conv_id="c1", workspace=str(ws))

    assert str(junk) in res["deleted"]
    assert not junk.exists()
    assert "读取清单" in caplog.text
    assert "开始遍历临时目录" in caplog.text
    assert "完成 总耗时" in caplog.text


class _HangingTool:
    async def execute(self, **kwargs):
        await asyncio.sleep(3600)


class _EchoTool:
    def __init__(self):
        self.seen = {}

    async def execute(self, **kwargs):
        self.seen = kwargs
        return ToolResult(success=True, message="ok")


class _BoomTool:
    async def execute(self, **kwargs):
        raise RuntimeError("boom")


def test_exec_tool_call_times_out():
    res = _run(R._exec_tool_call(
        _HangingTool(), "cleanup_temp", {}, role="main", conv_id="c1",
        workspace="", config={"guards": {"tool_timeout_s": 0.05}}, memory=None,
    ))
    assert res.success is False
    assert "超时" in res.message


def test_exec_tool_call_passes_context_args():
    tool = _EchoTool()
    res = _run(R._exec_tool_call(
        tool, "file_read", {"file": "a.py"}, role="main", conv_id="c1",
        workspace="ws", config={}, memory="mem",
    ))
    assert res.success is True
    assert tool.seen["file"] == "a.py"
    assert tool.seen["__conv_id__"] == "c1"
    assert tool.seen["__workspace__"] == "ws"
    assert tool.seen["__config__"] == {}
    assert tool.seen["__memory__"] == "mem"


def test_exec_tool_call_wraps_exception():
    res = _run(R._exec_tool_call(
        _BoomTool(), "file_read", {}, role="main", conv_id="c1",
        workspace="", config={}, memory=None,
    ))
    assert res.success is False
    assert "boom" in res.message


def test_exec_tool_call_conflicting_kwargs_as_failure():
    res = _run(R._exec_tool_call(
        _EchoTool(), "file_read", {"__conv_id__": "dup"}, role="main",
        conv_id="c1", workspace="", config={}, memory=None,
    ))
    assert res.success is False
    assert "工具执行异常" in res.message


def test_long_running_tools_exempt_from_timeout():
    assert "command" in R._LONG_RUNNING_TOOLS
    assert "subtask" in R._LONG_RUNNING_TOOLS
    assert "cleanup_temp" not in R._LONG_RUNNING_TOOLS
    assert R._tool_timeout_s({"guards": {"tool_timeout_s": 0}}) == 0
    assert R._tool_timeout_s({}) == R.TOOL_TIMEOUT_DEFAULT_S
