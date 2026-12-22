# -*- coding: utf-8 -*-
"""崩溃恢复重发监管 + command 孤儿进程清理回归用例。

覆盖：
1. journal 的 assistant 工具声明带 started_at（旧 journal 用行级 ts 兜底），
   pending_recovery 把它透出给恢复流程；
2. 重发预算按工具类型计算（command 用自身 timeout/配置上限并受硬顶约束）；
3. 已运行时长达到预算 → 判定超时、不再重发（回填结果 + emit 事件）；
4. 未达预算 → 仍按剩余预算重发；
5. 孤儿进程登记/注销、清理时按精确 PID + 命令行匹配 + 登记者存活三重核对。
"""
import asyncio
import json
import os
import tempfile
import time
from unittest import mock

from conftest import _CFG, FakeWs


class _DoneLLM:
    def __init__(self, text="已完成。"):
        self.text = text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("text", self.text)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _ckpt(tmp, conv_id, cfg=None):
    from backend.orchestration.checkpoint import CheckpointManager
    return CheckpointManager(tmp, conv_id, cfg or _CFG)


def _seed_crash(tmp, conv_id, name="command", arguments=None, started_at=None,
                tool_call_id="tc-cmd"):
    ckpt = _ckpt(tmp, conv_id)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    tc = {"id": tool_call_id,
          "function": {"name": name, "arguments": arguments or json.dumps({"command": "echo hi"})}}
    if started_at is not None:
        tc["started_at"] = started_at
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "执行中", "tool_calls": [tc],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": tool_call_id, "name": name, "status": "pending",
    })
    return ckpt


def _mk_env(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    conv_id = mm.create_conversation()["id"]
    mm.ensure_conversation(conv_id)
    return mm, PipelineStore(mm.conn, mm.conn_lock), conv_id


def _run_recovery(tmp, conv_id, mm, st, ws=None):
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState

    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = ws or FakeWs()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state, ctx, st))
    return state, ctx, ws


def test_journal_carries_started_at_and_ts(tmp_path):
    """assistant 工具声明落盘带 started_at，行级带 ts；恢复提取同一值。"""
    tmp = str(tmp_path)
    started = time.time() - 42
    ckpt = _seed_crash(tmp, "conv-stamp", started_at=started)

    entries = ckpt.read_journal()
    assert entries[0]["tool_calls"][0]["started_at"] == started
    assert entries[0]["ts"] > 0

    rec = ckpt.pending_recovery()
    assert rec is not None
    assert rec["in_flight_list"][0]["started_at"] == started


def test_journal_without_started_at_falls_back_to_row_ts(tmp_path):
    """旧 journal（无 started_at）用行级 ts 兜底，恢复仍能算出已运行时长。"""
    tmp = str(tmp_path)
    ckpt = _seed_crash(tmp, "conv-legacy")
    rec = ckpt.pending_recovery()
    assert rec is not None
    assert rec["in_flight_list"][0]["started_at"] > 0


def test_resend_budget_by_tool_kind():
    """重发预算：非 command 固定兜底值，command 取自身 timeout/配置上限并受硬顶约束。"""
    from backend.orchestration.fsm import _RESEND_TIMEOUT_S, _resend_total_budget_s

    cfg = {"guards": {"command_timeout_s": 1800, "command_timeout_hard_max_s": 7200}}
    assert _resend_total_budget_s("apply_patch", {}, cfg) == float(_RESEND_TIMEOUT_S)
    assert _resend_total_budget_s("command", {}, cfg) == 1800.0
    assert _resend_total_budget_s("command", {"timeout": 300}, cfg) == 300.0
    assert _resend_total_budget_s("command", {"timeout": 99999}, cfg) == 7200.0
    assert _resend_total_budget_s("command", {"timeout": "x"}, cfg) == 1800.0


def test_overdue_command_not_resent(tmp_path, monkeypatch):
    """已运行超过预算的 command 判定超时：不重发、回填超时结果并推事件。"""
    tmp = str(tmp_path)
    marker = os.path.join(tmp, "resent.txt")
    args = json.dumps({"command": f'echo x > "{marker}"'})
    mm, st, conv_id = _mk_env(tmp)
    _seed_crash(tmp, conv_id, arguments=args, started_at=time.time() - 3000)
    assert _ckpt(tmp, conv_id).pending_recovery() is not None

    state, ctx, ws = _run_recovery(tmp, conv_id, mm, st)

    assert not os.path.exists(marker), "超时命令不应被重发执行"
    events = [e for e in ws.sent if e.get("type") == "tool_event"]
    assert any("判定超时" in (e.get("message") or "") for e in events), ws.sent
    content = (state.idempotency_map or {}).get("tc-cmd", {}).get("content") or ""
    assert "超时" in content and "3000" in content, content
    assert any("超时" in (e.get("content") or "") for e in ctx.recovered_journal), \
        "超时结论应进入恢复上下文"


def test_fresh_command_still_resent(tmp_path, monkeypatch):
    """未超预算的 command 仍按恢复流程重发执行（复用同一 tool_call_id）。"""
    tmp = str(tmp_path)
    marker = os.path.join(tmp, "resent.txt")
    args = json.dumps({"command": f'echo x > "{marker}"'})
    mm, st, conv_id = _mk_env(tmp)
    _seed_crash(tmp, conv_id, arguments=args, started_at=time.time() - 5)
    monkeypatch.setattr("backend.config.get_data_dir", lambda: tmp)
    monkeypatch.setattr(
        "backend.core.context.request_external_access",
        mock.AsyncMock(return_value=True),
    )

    state, ctx, ws = _run_recovery(tmp, conv_id, mm, st)

    assert os.path.exists(marker), "未超预算的命令应被重发执行"
    content = (state.idempotency_map or {}).get("tc-cmd", {}).get("content") or ""
    assert content, "重发结果应回填幂等表"
    assert "超时" not in content


def test_orphan_register_and_unregister(tmp_path):
    """登记/注销读写真值：注销只摘掉对应 pid。"""
    from backend.orchestration.orphan_procs import (
        register_command_proc, registry_path, unregister_command_proc,
    )

    tmp = str(tmp_path)
    asyncio.run(register_command_proc(tmp, 111, "conv-a", "echo aaa", "tc-1"))
    asyncio.run(register_command_proc(tmp, 222, "conv-b", "echo bbb", "tc-2"))
    with open(registry_path(tmp), encoding="utf-8") as f:
        assert len([line for line in f if line.strip()]) == 2

    asyncio.run(unregister_command_proc(tmp, 111))
    with open(registry_path(tmp), encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    assert [row["pid"] for row in rows] == [222]


def test_cleanup_skips_exited_and_mismatched(tmp_path, monkeypatch):
    """进程已退出 / 命令行不匹配（疑似 PID 复用）都不终止，登记表清空。"""
    from backend.orchestration import orphan_procs as op

    tmp = str(tmp_path)
    asyncio.run(op.register_command_proc(tmp, 333, "conv-c", "echo gone-now-please", "tc-3"))
    asyncio.run(op.register_command_proc(tmp, 444, "conv-d", "echo keep-me-longer", "tc-4"))

    async def fake_query(pids):
        return {444: {"name": "cmd.exe", "cmd": "cmd.exe /c something-else-entirely"}}

    async def fake_kill(pid):
        raise AssertionError(f"不应终止 pid={pid}")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(tmp))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert reasons[333] == "进程已退出"
    assert "命令行不匹配" in reasons[444]


def test_cleanup_kills_matched_pid(tmp_path, monkeypatch):
    """命令行匹配的遗留进程被定点终止，清理后登记表为空。"""
    from backend.orchestration import orphan_procs as op

    tmp = str(tmp_path)
    asyncio.run(op.register_command_proc(tmp, 555, "conv-e", "echo hello-orphan", "tc-5"))
    killed = []

    async def fake_query(pids):
        return {555: {"name": "cmd.exe", "cmd": "cmd.exe /c echo hello-orphan"}}

    async def fake_kill(pid):
        killed.append(pid)
        return True

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(tmp))
    assert killed == [555]
    assert report["killed"] and report["killed"][0]["pid"] == 555
    with open(op.registry_path(tmp), encoding="utf-8") as f:
        assert not [line for line in f if line.strip()]


def test_cleanup_keeps_row_when_owner_alive(tmp_path, monkeypatch):
    """登记者进程仍在运行（另一实例）时跳过，避免误杀活动子进程。"""
    from backend.orchestration import orphan_procs as op

    tmp = str(tmp_path)
    owner = os.getpid() + 123456
    os.makedirs(os.path.dirname(op.registry_path(tmp)), exist_ok=True)
    with open(op.registry_path(tmp), "w", encoding="utf-8") as f:
        f.write(json.dumps({
            "pid": 666, "owner_pid": owner, "command": "echo owner-alive",
            "tool_call_id": "tc-6", "started_at": time.time(),
        }, ensure_ascii=False) + "\n")

    async def fake_query(pids):
        return {
            666: {"name": "cmd.exe", "cmd": "cmd.exe /c echo owner-alive"},
            owner: {"name": "python.exe", "cmd": "python -m uvicorn backend.main:app"},
        }

    async def fake_kill(pid):
        raise AssertionError("登记者仍存活，不应清理")

    monkeypatch.setattr(op, "_query_processes", fake_query)
    monkeypatch.setattr(op, "_kill_pid", fake_kill)

    report = asyncio.run(op.cleanup_orphans(tmp))
    assert report["killed"] == []
    reasons = {item["pid"]: item["reason"] for item in report["skipped"]}
    assert reasons[666] == "登记者仍在运行"


def test_command_registers_then_unregisters(tmp_path, monkeypatch):
    """command 执行期间登记 pid，结束后注销，登记表不留残余。"""
    from backend.core import context
    from backend.orchestration.orphan_procs import registry_path
    from backend.tools.command_tools import CommandTool

    tmp = str(tmp_path)
    context.workspace_var.set(tmp)
    context.config_var.set({"guards": {}})
    context.cancel_event_var.set(None)
    context.ws_var.set(None)
    monkeypatch.setattr("backend.config.get_data_dir", lambda: tmp)

    with mock.patch("backend.core.context.request_external_access",
                    new=mock.AsyncMock(return_value=True)):
        result = asyncio.run(CommandTool().execute(
            "echo hello", timeout=20, __conv_id__="conv-cmd"))

    assert result.success is True, result.message
    path = registry_path(tmp)
    rows = []
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(line) for line in f if line.strip()]
    assert rows == [], f"命令结束后应注销登记：{rows}"
