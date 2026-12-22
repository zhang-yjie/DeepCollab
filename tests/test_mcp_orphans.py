import asyncio
import json
import os
import sys
import time

import pytest

from backend.orchestration import orphan_procs as op

_BASE = 4000000


def _write_registry(data_dir: str, rows: list[dict], name: str | None = None) -> str:
    path = op.registry_path(data_dir, op.MCP_REG_NAME if name is None else name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
    return path


def _read_registry(data_dir: str, name: str | None = None) -> list[dict]:
    path = op.registry_path(data_dir, op.MCP_REG_NAME if name is None else name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def _row(pid: int, command: str, owner: int = _BASE + 1) -> dict:
    return {
        "pid": pid,
        "owner_pid": owner,
        "conv_id": "mcp:fake",
        "command": command,
        "started_at": time.time(),
    }


def test_mcp_registry_path_is_separate(tmp_path):
    """MCP 登记表与 command 登记表落在不同文件。"""
    tmp = str(tmp_path)
    assert op.registry_path(tmp).endswith("command_procs.jsonl")
    assert op.registry_path(tmp, op.MCP_REG_NAME).endswith("mcp_procs.jsonl")


def test_named_tables_do_not_mix(tmp_path):
    """两张表各自读写，互不覆盖。"""
    tmp = str(tmp_path)
    asyncio.run(op.register_command_proc(tmp, 111, "conv-a", "python command_side.py"))
    asyncio.run(op.register_command_proc(
        tmp, 222, "mcp:fake", "python fake_server.py", name=op.MCP_REG_NAME))

    assert [row["pid"] for row in _read_registry(tmp, "")] == [111]
    assert [row["pid"] for row in _read_registry(tmp)] == [222]

    asyncio.run(op.unregister_command_proc(tmp, 222, name=op.MCP_REG_NAME))
    assert _read_registry(tmp) == []
    assert [row["pid"] for row in _read_registry(tmp, "")] == [111]


def test_loose_match_accepts_quoted_path():
    """Windows 会把含空格的路径加引号；宽松匹配必须容忍，严格匹配必须拒绝。"""
    registered = r"D:\soft\python 3.13.0\python.exe C:\mcp\fake_server.py --tag plain"
    actual = r'"D:\soft\python 3.13.0\python.exe" C:\mcp\fake_server.py --tag plain'
    assert op._match_command(actual, registered, loose=True) is True
    assert op._match_command(actual, registered, loose=False) is False


def test_short_command_never_matches():
    """过短的登记命令不参与匹配，避免任意 pid 被当成命中。"""
    assert op._match_command("python.exe -c x", "py", loose=True) is False


def test_cleanup_mcp_kills_quoted_orphan(tmp_path, monkeypatch):
    """后端已死 + 命令行引号差异：仍能识别并定点终止，登记表清空。"""
    tmp = str(tmp_path)
    registered = r"D:\soft\python 3.13.0\python.exe C:\mcp\fake_server.py --tag plain"
    actual = r'"D:\soft\python 3.13.0\python.exe" C:\mcp\fake_server.py --tag plain'
    _write_registry(tmp, [_row(555, registered, owner=_BASE + 1)])
    killed = []

    async def fake_query(pids):
        return {555: {"name": "python.exe", "cmd": actual}}

    async def fake_kill(pid):
        killed.append(pid)
        return True

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(
        tmp, name=op.MCP_REG_NAME, loose_match=True))
    assert killed == [555]
    assert [item["pid"] for item in report["killed"]] == [555]
    assert _read_registry(tmp) == []


def test_cleanup_mcp_skips_when_owner_alive(tmp_path, monkeypatch):
    """登记者仍存活（另一个实例在用）时不终止，登记保留。"""
    tmp = str(tmp_path)
    owner = _BASE + 2
    _write_registry(tmp, [_row(666, "python fake_server.py --tag plain", owner=owner)])

    async def fake_query(pids):
        return {
            666: {"name": "python.exe", "cmd": "python fake_server.py --tag plain"},
            owner: {"name": "python.exe", "cmd": "python -m uvicorn backend.main:app"},
        }

    async def fake_kill(pid):
        raise AssertionError(f"登记者仍存活，不应终止 pid={pid}")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(
        tmp, name=op.MCP_REG_NAME, loose_match=True))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert reasons[666] == "登记者仍在运行"
    assert [row["pid"] for row in _read_registry(tmp)] == [666]


def test_cleanup_mcp_skips_pid_reuse(tmp_path, monkeypatch):
    """命令行不匹配说明 pid 已被复用，不终止且摘掉登记。"""
    tmp = str(tmp_path)
    _write_registry(tmp, [_row(777, "python fake_server.py --tag plain")])

    async def fake_query(pids):
        return {777: {"name": "notepad.exe", "cmd": "notepad.exe C:\\some\\other.txt"}}

    async def fake_kill(pid):
        raise AssertionError(f"命令行不匹配，不应终止 pid={pid}")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(
        tmp, name=op.MCP_REG_NAME, loose_match=True))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert "命令行不匹配" in reasons[777]
    assert _read_registry(tmp) == []


def test_cleanup_mcp_removes_exited_entry(tmp_path, monkeypatch):
    """进程自身已退出：无需终止，登记项直接摘掉。"""
    tmp = str(tmp_path)
    _write_registry(tmp, [_row(888, "python fake_server.py --tag plain")])

    async def fake_query(pids):
        return {}

    async def fake_kill(pid):
        raise AssertionError(f"进程已退出，不应终止 pid={pid}")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(
        tmp, name=op.MCP_REG_NAME, loose_match=True))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert reasons[888] == "进程已退出"
    assert _read_registry(tmp) == []


def test_mcp_cleanup_leaves_command_table_intact(tmp_path, monkeypatch):
    """清理 MCP 遗留不会碰 command 登记表。"""
    tmp = str(tmp_path)
    asyncio.run(op.register_command_proc(tmp, 999, "conv-z", "echo command-table-entry"))
    _write_registry(tmp, [_row(1010, "python fake_server.py --tag plain")])

    async def fake_query(pids):
        return {1010: {"name": "python.exe", "cmd": "python fake_server.py --tag plain"}}

    async def fake_kill(pid):
        return True

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(
        tmp, name=op.MCP_REG_NAME, loose_match=True))
    assert [item["pid"] for item in report["killed"]] == [1010]
    assert [row["pid"] for row in _read_registry(tmp, "")] == [999]


def test_command_table_cleanup_uses_strict_match(tmp_path, monkeypatch):
    """command 表仍按严格匹配，不会因本轮改动放宽。"""
    tmp = str(tmp_path)
    registered = r"D:\soft\python 3.13.0\python.exe C:\mcp\fake_server.py"
    actual = r'"D:\soft\python 3.13.0\python.exe" C:\mcp\fake_server.py'
    _write_registry(tmp, [_row(1111, registered)], name="")

    async def fake_query(pids):
        return {1111: {"name": "python.exe", "cmd": actual}}

    async def fake_kill(pid):
        raise AssertionError("command 表严格匹配不应命中带引号命令行")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(tmp))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert "命令行不匹配" in reasons[1111]


def test_mcp_client_registers_and_unregisters(tmp_path):
    """真实连接：登记 pid/owner/命令行；断开后登记项消失。"""
    from backend.tools import mcp_stdio
    from backend.tools.mcp_bridge import reset_mcp_tools
    from tests import test_mcp_stdio as T

    script = os.path.join(str(tmp_path), "fake_server.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(T._FAKE_SERVER)

    reset_mcp_tools()
    mcp_stdio.reset_approvals()

    async def _go():
        await mcp_stdio.connect_server(
            T._spec(script), data_dir=str(tmp_path), confirm=lambda spec: True)
        rows = _read_registry(str(tmp_path))
        assert len(rows) == 1, f"连接后应有一条登记：{rows}"
        assert rows[0]["pid"] > 0
        assert rows[0]["owner_pid"] == os.getpid()
        assert rows[0]["conv_id"] == "mcp:fake"
        assert "fake_server.py" in rows[0]["command"]
        assert "--tag" in rows[0]["command"]
        await mcp_stdio.disconnect_server("fake")
        return _read_registry(str(tmp_path))

    try:
        after = asyncio.run(_go())
    finally:
        mcp_stdio._clients.clear()
        mcp_stdio.reset_approvals()
        reset_mcp_tools()
    assert after == [], f"断开后登记应清空：{after}"


def test_cleanup_kills_real_orphan_process(tmp_path):
    """真实子进程 + 模拟后端已死：启动时清理确实终止进程并摘掉登记。"""
    tmp = str(tmp_path)

    async def _probe():
        return await op._query_processes([os.getpid()])

    if not asyncio.run(_probe()):
        pytest.skip("当前环境无法查询进程（PowerShell 不可用），跳过真实清理用例")

    async def _go():
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-c", "import time; time.sleep(90)",
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        command = f"{sys.executable} -c import time; time.sleep(90)"
        _write_registry(tmp, [_row(proc.pid, command, owner=_BASE + 3)])
        report = await op.cleanup_orphans(
            tmp, name=op.MCP_REG_NAME, loose_match=True)
        try:
            await asyncio.wait_for(proc.wait(), timeout=15)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return None, report
        return proc.returncode, report

    returncode, report = asyncio.run(_go())
    assert returncode is not None, f"遗留进程未被终止：{report}"
    assert report["killed"], f"报告应记录终止：{report}"
    assert _read_registry(tmp) == []
