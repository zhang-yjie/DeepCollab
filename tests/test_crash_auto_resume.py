# -*- coding: utf-8 -*-
"""tests/test_crash_auto_resume.py — 崩溃/中断自动续跑。

覆盖：
1. 中断保留 journal（interrupted 状态）+ pending_recovery 命中双状态 + 超龄放弃
2. journal 回放条数上限（in_flight 仍按完整 journal 判定）
3. fsm 收尾按中断原因决定保留/归档 journal
4. 主循环同进程自动续跑（上限、开关、计数归零）
5. 重启后跨进程自动续跑（启动登记 + ws 连接发起）
"""
import asyncio
import json
import os
import time

import pytest

from conftest import _CFG, FakeWs


def _ckpt(tmp, conv_id, cfg=None):
    from backend.orchestration.checkpoint import CheckpointManager
    return CheckpointManager(tmp, conv_id, cfg or {"checkpoint": {"enabled": True}})


def _seed(ckpt, tool_call_id="tc-1", name="file_read"):
    ckpt.mark_started(turn=1, mode="solo", token_total=10)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "查证中", "reasoning_content": "先看源码",
        "tool_calls": [{"id": tool_call_id,
                        "function": {"name": name, "arguments": json.dumps({"path": "a.py"})}}],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": tool_call_id, "name": name, "status": "pending",
    })


def test_finish_interrupted_keeps_journal(tmp_path):
    """keep_journal=True 的中断收尾保留 journal，pending_recovery 命中 interrupted。"""
    ckpt = _ckpt(str(tmp_path), "conv-keep")
    _seed(ckpt)
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    assert os.path.exists(ckpt.journal_path), "中断收尾应保留 journal"
    rec = ckpt.pending_recovery()
    assert rec is not None, "interrupted 检查点应可恢复"
    assert rec["status"] == "interrupted"
    assert rec["interrupt_reason"] == "llm_error"
    assert rec["entries"], "journal 条目应可回放"
    assert [i["tool_call_id"] for i in rec["in_flight_list"]] == ["tc-1"]


def test_finish_abort_archives_journal(tmp_path):
    """默认收尾（用户停止/正常结束）仍归档删除 journal。"""
    ckpt = _ckpt(str(tmp_path), "conv-abort")
    _seed(ckpt)
    ckpt.finish("abort", reason="user")

    assert not os.path.exists(ckpt.journal_path), "默认收尾应删除 journal"
    assert ckpt.pending_recovery() is None, "abort 检查点不应被恢复"
    assert (ckpt.read_meta() or {}).get("status") == "abort"


def test_interrupted_checkpoint_max_age(tmp_path):
    """超龄的 interrupted 检查点放弃恢复（now 后移 25 小时）。"""
    ckpt = _ckpt(str(tmp_path), "conv-age")
    _seed(ckpt)
    ckpt.finish("interrupted", reason="disconnect", keep_journal=True)

    assert ckpt.pending_recovery() is not None
    assert ckpt.pending_recovery(now=time.time() + 25 * 3600) is None, "超过 max_age_hours 应放弃"


def test_journal_replay_limit_keeps_in_flight(tmp_path):
    """回放条数上限只裁回放窗口，in_flight 仍按完整 journal 判定。"""
    cfg = {"checkpoint": {"enabled": True, "journal_replay_max_entries": 2}}
    ckpt = _ckpt(str(tmp_path), "conv-limit", cfg)
    ckpt.mark_started(turn=1, mode="solo", token_total=10)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "第一轮",
        "tool_calls": [{"id": "tc-old", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "tc-old", "name": "file_read",
        "status": "done", "content": "旧结果", "success": True,
    })
    ckpt.append_journal({
        "seq": 3, "role": "assistant", "content": "第二轮",
        "tool_calls": [{"id": "tc-tail", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 4, "role": "tool", "tool_call_id": "tc-tail", "name": "file_read", "status": "pending",
    })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    rec = ckpt.pending_recovery()
    assert len(rec["entries"]) == 2 and rec["entries_truncated"] is True
    assert [e.get("seq") for e in rec["entries"]] == [3, 4]
    assert [i["tool_call_id"] for i in rec["in_flight_list"]] == ["tc-tail"]


def test_default_config_enables_auto_resume():
    """DEFAULT_CONFIG 默认开启崩溃续跑，且上限为 3 次。"""
    from backend.config import DEFAULT_CONFIG
    from backend.orchestration.checkpoint import DEFAULT_CHECKPOINT_CONFIG

    cfg = DEFAULT_CONFIG.get("checkpoint") or {}
    assert cfg.get("auto_resume") is True
    assert int(cfg.get("auto_resume_max") or 0) == 3
    assert DEFAULT_CHECKPOINT_CONFIG.get("auto_resume") is True


class _FlakyLLM:
    """首轮产出工具调用（落 journal），次轮抛异常 → llm_error 中断。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.calls == 1:
            yield ("tool_calls", [{
                "id": "tc-r1",
                "function": {"name": "file_read", "arguments": json.dumps({"path": "probe.txt"})},
            }])
            yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})
            return
        raise RuntimeError("stream boom")


class _DoneLLM:
    def __init__(self, text="已完成。"):
        self.text = text

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("text", self.text)
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _mk_conv(tmp):
    from backend.memory.store import MemoryManager
    from backend.orchestration.store import PipelineStore

    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    st = PipelineStore(mm.conn, mm.conn_lock)
    return mm, st, conv_id


def _ctx(mm, conv_id, tmp, llm):
    from backend.orchestration.fsm import FsmContext
    return FsmContext(websocket=FakeWs(), memory=mm, llm_manager=llm, config=_CFG,
                      conv_id=conv_id, user_message="继续", workspace=tmp)


def test_step_keeps_journal_on_llm_error(tmp_path):
    """llm_error 中断收尾：meta 置 interrupted 且 journal 保留（含已完成的工具结果）。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import step
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm, st, conv_id = _mk_conv(tmp)
    with open(os.path.join(tmp, "probe.txt"), "w", encoding="utf-8") as f:
        f.write("probe\n")
    state = PipelineState(conv_id=conv_id, mode="solo")
    ctx = _ctx(mm, conv_id, tmp, _FlakyLLM())
    asyncio.run(step(state, ctx, st))

    assert state.abort_reason == "llm_error"
    ck = CheckpointManager(tmp, conv_id, _CFG)
    meta = ck.read_meta()
    assert meta is not None
    assert meta.get("status") == "interrupted", "可续跑中断应保留 interrupt 态"
    assert meta.get("recovery_reason") == "llm_error"
    assert os.path.exists(ck.journal_path), "中断收尾不应删除 journal"
    entries = ck.read_journal()
    assert any(e.get("role") == "tool" and e.get("status") == "done" for e in entries), \
        "中断前已完成的工具结果应留在 journal"


def test_step_archives_journal_on_user_stop(monkeypatch, tmp_path):
    """用户主动停止（abort_reason=user）不在续跑白名单：journal 归档删除。"""
    from backend.orchestration import role_runner
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import step
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm, st, conv_id = _mk_conv(tmp)
    ck = CheckpointManager(tmp, conv_id, _CFG)
    ck.mark_started(turn=1, mode="solo", token_total=0)
    ck.append_journal({"seq": 1, "role": "assistant", "content": "半截输出"})
    assert os.path.exists(ck.journal_path)

    async def _fake_run_role_turn(state, ctx, rc, msgs, tools, **kwargs):
        state.abort_reason = "user"
        return {"text": "已停止", "reasoning": "", "tool_results": [], "usage": {}, "stopped": True}

    monkeypatch.setattr(role_runner, "run_role_turn", _fake_run_role_turn)
    state = PipelineState(conv_id=conv_id, mode="solo")
    ctx = _ctx(mm, conv_id, tmp, _DoneLLM())
    asyncio.run(step(state, ctx, st))

    assert not os.path.exists(ck.journal_path), "用户停止应归档删除 journal"
    assert (ck.read_meta() or {}).get("status") == "abort"
    assert ck.pending_recovery() is None


def test_step_archives_journal_on_turn_done(tmp_path):
    """正常完成：meta 置 done 且 journal 归档删除。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import step
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm, st, conv_id = _mk_conv(tmp)
    state = PipelineState(conv_id=conv_id, mode="solo")
    ctx = _ctx(mm, conv_id, tmp, _DoneLLM())
    asyncio.run(step(state, ctx, st))

    assert state.turn_done, "正常收尾应置 turn_done"
    ck = CheckpointManager(tmp, conv_id, _CFG)
    assert (ck.read_meta() or {}).get("status") == "done"
    assert not os.path.exists(ck.journal_path)


def test_step_recovers_interrupted_checkpoint(tmp_path):
    """中断保留的检查点在下一轮 step 被命中并回放到上下文（不重复劳动）。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import step
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm, st, conv_id = _mk_conv(tmp)
    ck = CheckpointManager(tmp, conv_id, _CFG)
    ck.mark_started(turn=1, mode="solo", token_total=0)
    ck.append_journal({
        "seq": 1, "role": "assistant", "content": "查证 A",
        "tool_calls": [{"id": "tc-a", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ck.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "tc-a", "name": "file_read",
        "status": "done", "content": "A 的结果", "success": True,
    })
    ck.finish("interrupted", reason="llm_error", keep_journal=True)

    state = PipelineState(conv_id=conv_id, mode="solo")
    ctx = _ctx(mm, conv_id, tmp, _DoneLLM())
    asyncio.run(step(state, ctx, st))

    rec = [e for e in ctx.websocket.sent if e.get("type") == "pipeline_recovered"]
    assert rec, "应 emit pipeline_recovered"
    assert rec[0].get("status") == "interrupted"
    assert rec[0].get("interrupt_reason") == "llm_error"
    assert ctx.recovered_journal, "journal 应回放到本轮上下文"
    assert any("A 的结果" in (m.get("content") or "") for m in ctx.recovered_journal)


def _cfg_auto(on=True, limit=3):
    cfg = dict(_CFG)
    cfg["checkpoint"] = {
        "enabled": True, "auto_resume": on, "auto_resume_max": limit,
        "max_age_hours": 24, "journal_max_bytes": 1048576, "journal_replay_max_entries": 60,
    }
    return cfg


def _seed_journal(tmp, conv_id, cfg):
    from backend.orchestration.checkpoint import CheckpointManager
    ck = CheckpointManager(tmp, conv_id, cfg)
    ck.mark_started(turn=1, mode="solo", token_total=0)
    ck.append_journal({
        "seq": 1, "role": "tool", "tool_call_id": "tc-done", "name": "file_read",
        "status": "done", "content": "已读到 a.py 的 12 行内容", "success": True,
    })
    return ck


def _turn_env(tmp, cfg):
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    mm, st, conv_id = _mk_conv(tmp)
    state = PipelineState(conv_id=conv_id, mode="solo")
    ws = FakeWs()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=None, config=cfg,
                     conv_id=conv_id, user_message="原任务", workspace=tmp)
    return mm, st, conv_id, state, ctx, ws


class _StepScript:
    """按脚本驱动 step：返回 abort_reason 或正常收尾。"""

    def __init__(self, abort_times=1, reason="llm_error"):
        self.calls = 0
        self.abort_times = abort_times
        self.reason = reason

    async def __call__(self, state, ctx, store):
        self.calls += 1
        if self.calls <= self.abort_times:
            state.abort_reason = self.reason
        else:
            state.turn_done = True
        return state


def _run_inline(monkeypatch, tmp, cfg, script):
    import backend.main as main_mod

    mm, st, conv_id, state, ctx, ws = _turn_env(tmp, cfg)
    _seed_journal(tmp, conv_id, cfg)
    monkeypatch.setattr(main_mod, "step", script)
    monkeypatch.setattr(main_mod, "get_data_dir", lambda: tmp)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    asyncio.run(main_mod._run_turn_with_protocol_retry(state, ctx, st, tmp, "原任务"))
    return state, ctx, ws, st


def test_inline_auto_resume_after_llm_error(monkeypatch, tmp_path):
    """llm_error 中断后自动续跑一次：续跑提示含中断前已完成的工具结果。"""
    tmp = str(tmp_path)
    script = _StepScript(abort_times=1)
    state, ctx, ws, st = _run_inline(monkeypatch, tmp, _cfg_auto(), script)

    assert script.calls >= 2, "中断后应自动再跑一轮 step"
    assert ctx.user_message.startswith("【系统自动续跑 1/3】")
    assert "已读到 a.py 的 12 行内容" in ctx.user_message, "应注入中断前已完成的工具结果摘要"
    assert ctx.checkpoint_recovered is False, "续跑应触发检查点回放"
    events = [e for e in ws.sent if e.get("type") == "auto_resume"]
    assert events and events[0].get("retry_no") == 1
    assert state.anchor_stats.get("auto_resume_count") == 1
    assert state.turn_done and not state.abort_reason


def test_inline_auto_resume_stops_at_limit(monkeypatch, tmp_path):
    """持续中断达到上限（3 次）后不再续跑，中断态保留给上层收尾。"""
    tmp = str(tmp_path)
    script = _StepScript(abort_times=99)
    state, ctx, ws, st = _run_inline(monkeypatch, tmp, _cfg_auto(limit=3), script)

    assert script.calls == 4, f"1 次原始 + 3 次续跑，实际 {script.calls}"
    assert state.anchor_stats.get("auto_resume_count") == 3
    assert state.abort_reason == "llm_error"
    assert len([e for e in ws.sent if e.get("type") == "auto_resume"]) == 3


def test_inline_auto_resume_disabled_by_config(monkeypatch, tmp_path):
    """配置关闭 auto_resume 时保持现行为（中断即停）。"""
    tmp = str(tmp_path)
    script = _StepScript(abort_times=99)
    state, ctx, ws, st = _run_inline(monkeypatch, tmp, _cfg_auto(on=False), script)

    assert script.calls == 1
    assert state.abort_reason == "llm_error"
    assert not [e for e in ws.sent if e.get("type") == "auto_resume"]
    assert ctx.user_message == "原任务"


def test_inline_auto_resume_skips_user_stop(monkeypatch, tmp_path):
    """用户主动停止（abort_reason=user）不在白名单：不自动续跑。"""
    tmp = str(tmp_path)
    script = _StepScript(abort_times=99, reason="user")
    state, ctx, ws, st = _run_inline(monkeypatch, tmp, _cfg_auto(), script)

    assert script.calls == 1
    assert state.abort_reason == "user"
    assert not [e for e in ws.sent if e.get("type") == "auto_resume"]


class _ChatWs:
    """chat_fsm 驱动用 WS：按序回放消息，耗尽后等待片刻再抛断线。"""

    def __init__(self, msgs, idle_wait=0.4):
        self.sent = []
        self._msgs = list(msgs)
        self._idle_wait = idle_wait

    async def accept(self):
        pass

    async def receive_json(self):
        if self._msgs:
            return self._msgs.pop(0)
        if self._idle_wait:
            await asyncio.sleep(self._idle_wait)
        from starlette.websockets import WebSocketDisconnect
        raise WebSocketDisconnect()

    async def send_json(self, payload):
        self.sent.append(payload)

    async def close(self):
        pass


def test_chat_turn_resets_resume_count(monkeypatch, tmp_path):
    """本轮成功完成后 auto_resume_count 归零（下一次中断重新计数）。"""
    import backend.main as main_mod
    from backend.main import chat_fsm
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    cfg = _cfg_auto()
    mm, st, conv_id = _mk_conv(tmp)
    state = PipelineState(conv_id=conv_id, mode="solo")
    state.anchor_stats = {"auto_resume_count": 2}
    st.save(state)

    async def _fake_step(state, ctx, store):
        state.turn_done = True
        return state

    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", None)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    monkeypatch.setattr(main_mod, "step", _fake_step)

    ws = _ChatWs([{"type": "chat", "conversation_id": conv_id, "content": "干活"}])
    asyncio.run(chat_fsm(ws))

    saved = st.load(conv_id)
    assert saved is not None
    assert (saved.anchor_stats or {}).get("auto_resume_count") == 0


def _interrupted_conv(tmp, conv_id, cfg, content="先前结果"):
    from backend.orchestration.checkpoint import CheckpointManager

    ck = CheckpointManager(tmp, conv_id, cfg)
    ck.mark_started(turn=1, mode="solo", token_total=0)
    ck.append_journal({
        "seq": 1, "role": "tool", "tool_call_id": "tc-1", "name": "file_read",
        "status": "done", "content": content, "success": True,
    })
    ck.finish("interrupted", reason="llm_error", keep_journal=True)
    return ck


def test_scan_pending_resumes_registers_only_resumable(monkeypatch, tmp_path):
    """启动扫描只登记 running/interrupted 且未超龄的会话。"""
    import backend.main as main_mod
    from backend.orchestration.checkpoint import CheckpointManager

    tmp = str(tmp_path)
    cfg = _cfg_auto()
    _interrupted_conv(tmp, "conv-live", cfg)

    ck_done = CheckpointManager(tmp, "conv-done", cfg)
    ck_done.mark_started(turn=1, mode="solo", token_total=0)
    ck_done.append_journal({"seq": 1, "role": "assistant", "content": "已完成"})
    ck_done.finish("done")

    ck_old = _interrupted_conv(tmp, "conv-old", cfg)
    with open(ck_old.meta_paths[0], encoding="utf-8") as f:
        stale = json.load(f)
    stale["written_at"] = time.time() - 30 * 3600
    with open(ck_old.meta_paths[0], "w", encoding="utf-8") as f:
        json.dump(stale, f, ensure_ascii=False)

    monkeypatch.setattr(main_mod, "get_data_dir", lambda: tmp)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    assert main_mod._scan_pending_resumes() == ["conv-live"]


def test_startup_auto_resume_runs_pending_conv(monkeypatch, tmp_path):
    """ws 连接后按登记表发起续跑：每会话一次、注入启动恢复事件、计数 +1。"""
    import backend.main as main_mod

    tmp = str(tmp_path)
    cfg = _cfg_auto()
    mm, st, conv_id = _mk_conv(tmp)
    _interrupted_conv(tmp, conv_id, cfg)
    from backend.orchestration.state import PipelineState

    state = st.load(conv_id) or PipelineState(conv_id=conv_id, mode="solo")
    state.mode = "solo"
    state.abort_reason = "llm_error"
    st.save(state)

    async def _fake_step(state, ctx, store):
        state.abort_reason = None
        state.turn_done = True
        return state

    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "llm_manager", None)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    monkeypatch.setattr(main_mod, "get_data_dir", lambda: tmp)
    monkeypatch.setattr(main_mod, "step", _fake_step)
    monkeypatch.setattr(main_mod, "_AUTO_RESUME_PENDING", {conv_id})

    ws = FakeWs()
    tasks: set = set()
    asyncio.run(main_mod._auto_resume_pending_turns(ws, tasks))

    assert not main_mod._AUTO_RESUME_PENDING, "登记表应被消费"
    events = [e for e in ws.sent if e.get("type") == "auto_resume"]
    assert events and events[0].get("resume_source") == "startup"
    assert events[0].get("retry_no") == 1
    saved = st.load(conv_id)
    assert (saved.anchor_stats or {}).get("auto_resume_count") == 0, "续跑成功完成后计数归零"
    assert saved.abort_reason is None and saved.turn_done

    asyncio.run(main_mod._auto_resume_pending_turns(ws, tasks))
    assert len([e for e in ws.sent if e.get("type") == "auto_resume"]) == 1, \
        "同一会话不重复自动续跑"


def test_startup_auto_resume_skips_when_limit_reached(monkeypatch, tmp_path):
    """自动续跑次数达上限的会话不再发起启动续跑。"""
    import backend.main as main_mod
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    cfg = _cfg_auto(limit=3)
    mm, st, conv_id = _mk_conv(tmp)
    _interrupted_conv(tmp, conv_id, cfg)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id, mode="solo")
    state.mode = "solo"
    state.anchor_stats = {"auto_resume_count": 3}
    st.save(state)

    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    monkeypatch.setattr(main_mod, "_AUTO_RESUME_PENDING", {conv_id})

    ws = FakeWs()
    asyncio.run(main_mod._auto_resume_pending_turns(ws, set()))

    assert not [e for e in ws.sent if e.get("type") == "auto_resume"], "达上限不发起续跑"
    assert (st.load(conv_id).anchor_stats or {}).get("auto_resume_count") == 3


def test_ws_connection_triggers_startup_auto_resume(monkeypatch, tmp_path):
    """WS 连接建立即触发遗留会话续跑（接线验证）。"""
    import backend.main as main_mod
    from backend.main import chat_fsm

    tmp = str(tmp_path)
    cfg = _cfg_auto()
    mm, st, conv_id = _mk_conv(tmp)
    called = []

    async def _fake_auto_resume(websocket, turn_tasks):
        called.append(len(turn_tasks))

    monkeypatch.setattr(main_mod, "memory", mm)
    monkeypatch.setattr(main_mod, "store", st)
    monkeypatch.setattr(main_mod, "config", None, raising=False)
    monkeypatch.setattr(main_mod, "load_config", lambda: cfg)
    monkeypatch.setattr(main_mod, "_auto_resume_pending_turns", _fake_auto_resume)
    monkeypatch.setattr(main_mod, "_AUTO_RESUME_PENDING", {"conv-hook"})

    ws = _ChatWs([{"type": "ping"}], idle_wait=0.3)
    asyncio.run(chat_fsm(ws))
    assert called, "连接建立后应触发遗留会话续跑"
