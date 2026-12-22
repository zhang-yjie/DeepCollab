# -*- coding: utf-8 -*-
"""test_iter13_crash_recovery.py — 崩溃恢复可靠性（评审记录 02 P1-1/P1-2 + 工业级差距 1）

覆盖：
1. P1-1 write-ahead：工具执行前落 pending 声明行（journal 可识别「已声明未完成」）
2. P1-1 in_flight 重发：崩溃现场（assistant tool_calls + 声明、无结果）→ 恢复重发
   （复用同一 tool_call_id）→ journal done 行 + 幂等 map 预热 + 上下文结果完整
3. P1-2 双持久化原子性：journal 为权威重建 state——delegate 产出 plan_list 未到
   step 尾部 save 时，恢复后 plan_list/stage_list/requirement_confirm 从 journal 回填；
   pipeline_state 表已含 plan_list 时恢复不丢（main.py 跳过 reset 的 fsm 侧效果）
4. 差距 1 故障注入：子进程构造崩溃现场后强杀（os._exit(9)，模拟 kill -9）→
   重启恢复 → 断言 checkpoint 文件残留、pending_recovery 命中、in_flight 重发、
   幂等写工具同内容重发无害（文件内容正确）

注：turn 正常结束时 checkpoint.finish() 会归档删除 journal（既有语义），
故 write-ahead / 重发结果的 journal 断言通过 spy 捕获 append_journal 完成。
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile

import pytest


from conftest import BACKEND_ROOT, _CFG, FakeWs as _Ws


class _DoneLLM:
    """恢复后模型直接收尾（不调工具）——验证 in_flight 重发由系统完成而非模型重试。"""

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        yield ("text", "已从检查点恢复，任务继续。")
        yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})


def _spy_append_journal(monkeypatch):
    """spy CheckpointManager.append_journal，返回捕获列表（原逻辑照常执行）。"""
    from backend.orchestration.checkpoint import CheckpointManager
    captured = []
    orig = CheckpointManager.append_journal

    def _spy(self, entry):
        captured.append(dict(entry))
        return orig(self, entry)

    monkeypatch.setattr(CheckpointManager, "append_journal", _spy)
    return captured




def test_write_ahead_pending_declaration(monkeypatch):
    """工具执行前 journal 先落 pending 声明行，执行后落结果行（write-ahead，P1-1）。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    captured = _spy_append_journal(monkeypatch)

    tmp = tempfile.mkdtemp(prefix="dc_13_wa_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    mm.ensure_conversation(conv_id)
    mm.add_message(conv_id, "user", "写入文件", msg_type="normal", source="direct", speaker="user")
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)

    class _WriteLLM:
        async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                         api_format="chat_completions", cancel_event=None, **kwargs):
            n_tool = sum(1 for m in messages if m.get("role") == "tool")
            if n_tool == 0:
                yield ("text", "")
                yield ("tool_calls", [{
                    "id": "tc-wa",
                    "function": {"name": "apply_patch",
                                 "arguments": json.dumps({"patch": "*** Begin Patch\n*** Add File: wa.txt\n+hello\n*** End Patch"})},
                }])
            else:
                yield ("text", "写入完成。")
            yield ("usage", {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15})

    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_WriteLLM(), config=_CFG,
                     conv_id=conv_id, user_message="写入文件", workspace=tmp)
    for _ in range(5):
        asyncio.run(step(state, ctx, st))
        if state.abort_reason or state.gate:
            break
        if any(e.get("type") == "done" for e in ws.sent):
            break

    tool_rows = [e for e in captured if e.get("role") == "tool"]
    assert tool_rows, "journal 应有工具行（spy 捕获）"
    assert tool_rows[0].get("status") == "pending", "执行前应有 pending 声明行（write-ahead）"
    assert tool_rows[-1].get("status") == "done" and tool_rows[-1].get("content"), \
        "执行后应有结果行（status=done + content）"
    assert tool_rows[0]["tool_call_id"] == tool_rows[-1]["tool_call_id"], "同一工具调用先声明后结果"




def _make_crash_checkpoint(tmp, conv_id, tool_call_id="tc-x", name="apply_patch", arguments=None):
    """构造崩溃现场：assistant tool_calls + write-ahead pending 声明、无结果行。"""
    from backend.orchestration.checkpoint import CheckpointManager
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    ckpt.mark_started(turn=1, mode="solo", token_total=50)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "执行中", "reasoning_content": "",
        "tool_calls": [{"id": tool_call_id,
                        "function": {"name": name, "arguments": arguments or json.dumps({"patch": "*** Begin Patch\n*** Add File: out.txt\n+x\n*** End Patch"})}}],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": tool_call_id, "name": name, "status": "pending",
    })
    return ckpt


def test_in_flight_resend_on_recovery(monkeypatch):
    """崩溃现场（声明无结果）→ fsm 恢复：in_flight 工具复用同一 tool_call_id 重发，
    结果回填 journal（done）+ 幂等 map 预热 + recovered_journal 结果完整。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, build_messages, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    captured = _spy_append_journal(monkeypatch)

    tmp = tempfile.mkdtemp(prefix="dc_13_resend_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    _make_crash_checkpoint(tmp, conv_id)

    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state, ctx, st))

    
    rec = [e for e in ws.sent if e.get("type") == "pipeline_recovered"]
    assert rec, "应 emit pipeline_recovered"
    assert rec[0]["in_flight"]["tool_call_id"] == "tc-x"
    
    events = [e for e in ws.sent if e.get("type") == "tool_event"]
    assert any("崩溃恢复" in (e.get("message") or "") for e in events), "应 emit 重发 tool_event"
    
    done = [e for e in captured if e.get("role") == "tool" and e.get("status") == "done"
            and e.get("tool_call_id") == "tc-x"]
    assert done, "重发结果应回填 journal（status=done）"
    
    assert state.idempotency_map.get("tc-x", {}).get("content"), "幂等 map 应预热 tc-x 结果"
    
    msgs = build_messages(state, ctx, role="main", persona="host")
    contents = [m.get("content", "") for m in msgs]
    assert any("执行中" in c for c in contents), "assistant 声明应回放"
    assert any("<tool_result>" in c for c in contents), "重发结果应进入恢复上下文"
    
    target = os.path.join(tmp, "out.txt")
    assert os.path.exists(target), "in_flight 工具应被重发执行"


def test_in_flight_resend_idempotent_second_crash():
    """重发结果已回填 journal 后，再次崩溃 → done_ids 命中，不重复重发。"""
    from backend.orchestration.checkpoint import CheckpointManager

    tmp = tempfile.mkdtemp(prefix="dc_13_resend2_")
    conv_id = "ckpt-resend2"
    _make_crash_checkpoint(tmp, conv_id)
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    rec = ckpt.pending_recovery()
    assert rec is not None
    assert [i["tool_call_id"] for i in rec["in_flight_list"]] == ["tc-x"]

    
    ckpt.append_journal({
        "seq": 3, "role": "tool", "tool_call_id": "tc-x", "name": "apply_patch",
        "content": "<tool_result>done</tool_result>", "success": True, "status": "done",
    })
    rec2 = ckpt.pending_recovery()
    assert rec2 is not None
    assert rec2["in_flight_list"] == [], "结果已回填 → 无 in_flight，不重复重发"
    assert rec2["in_flight"]["tool_call_id"] is None




def _delegate_tool_row(tool_call_id="tc-plan"):
    """delegate 工具结果行（AnchorTool 回填格式：ToolResult.to_dict 含 data.plan_list）。"""
    payload = {
        "success": True,
        "message": "专家计划完成",
        "data": {
            "plan_list": [{"id": 1, "step": "步骤一", "verifiable": "验证点一"},
                          {"id": 2, "step": "步骤二", "verifiable": "验证点二"}],
            "stage_list": [],
            "requirement_confirm": "需求确认书内容",
            "assumptions": [],
        },
    }
    return {
        "seq": 2, "role": "tool", "tool_call_id": tool_call_id, "name": "delegate",
        "content": "<tool_result>\n" + json.dumps(payload, ensure_ascii=False) + "\n</tool_result>",
        "success": True, "status": "done",
    }


def test_restore_state_from_journal_plan_list():
    """pipeline_state 表落后于 journal（delegate 产出 plan_list 后、step 尾部 save 前
    崩溃）→ 恢复时从 journal 权威重建 plan_list/stage_list/requirement_confirm。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_13_p12_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    ckpt.mark_started(turn=1, mode="plan", token_total=50)
    ckpt.append_journal({"seq": 1, "role": "assistant", "content": "委派专家出计划",
                         "reasoning_content": "", "tool_calls": [
                             {"id": "tc-plan", "function": {"name": "delegate",
                                                             "arguments": json.dumps({"goal": "出计划", "role": "expert"})}}]})
    ckpt.append_journal(_delegate_tool_row())

    st = PipelineStore(mm.conn, mm.conn_lock)
    
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state, ctx, st))

    
    
    assert state.plan_list, "恢复后 plan_list 应从 journal 重建"
    assert len(state.plan_list) == 2 and state.plan_list[0]["step"] == "步骤一"
    assert (state.requirement_confirm or {}).get("content") == "需求确认书内容"
    assert state.mode == "solo"
    
    delegate_events = [e for e in ws.sent if e.get("type") == "anchor_delegate_start"]
    assert not delegate_events, "恢复后不应重复委派"


def test_recovery_keeps_existing_plan_list():
    """pipeline_state 表已含 plan_list（正常 save 路径）→ 恢复后 plan_list 保留不丢
    （main.py 跳过 reset_for_new_turn 的 fsm 侧效果）。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    tmp = tempfile.mkdtemp(prefix="dc_13_p12b_")
    mm = MemoryManager(data_dir=tmp)
    conv = mm.create_conversation()
    conv_id = conv["id"]
    _make_crash_checkpoint(tmp, conv_id)

    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    
    
    state.plan_list = [{"id": 1, "step": "已有计划一", "verifiable": ""},
                       {"id": 2, "step": "已有计划二", "verifiable": ""}]
    state.mode = "plan"
    st.save(state)

    state2 = st.load(conv_id)
    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state2, ctx, st))

    assert state2.plan_list, "恢复后 plan_list 应保留（不因恢复被清空）"
    assert state2.plan_list[0]["step"] == "已有计划一"
    assert state2.mode == "plan", "表已存 plan 模式 + 2 步计划 → 恢复后仍为 plan（不重新判档）"




_CRASH_SCRIPT = r"""
import asyncio, json, os, sys
BACKEND_ROOT = sys.argv[1]
tmp = sys.argv[2]
conv_id = sys.argv[3]
sys.path.insert(0, BACKEND_ROOT)

async def main():
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    mm = MemoryManager(data_dir=tmp)
    ckpt = CheckpointManager(tmp, conv_id, {"checkpoint": {"enabled": True}})
    ckpt.mark_started(turn=1, mode="solo", token_total=50)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "写文件", "reasoning_content": "",
        "tool_calls": [{"id": "tc-kill", "function": {"name": "apply_patch",
                        "arguments": json.dumps({"patch": f"*** Begin Patch\n*** Add File: {os.path.join(tmp, 'kill.txt')}\n+boom\n*** End Patch"})}}],
    })
    ckpt.append_journal({"seq": 2, "role": "tool", "tool_call_id": "tc-kill", "name": "apply_patch", "status": "pending"})
    # 模拟「工具已执行成功 → journal append 前」崩溃窗口：真实执行写文件但不回填结果
    from backend.tools import tool_registry
    from backend.core.context import set_request_context
    set_request_context(workspace=tmp)
    tool = tool_registry.get("apply_patch")
    await tool.execute(patch=f"*** Begin Patch\n*** Add File: {os.path.join(tmp, 'kill.txt')}\n+boom\n*** End Patch",
                       __conv_id__=conv_id, __workspace__=tmp,
                       __config__={"checkpoint": {"enabled": True}}, __memory__=mm)
    # 强杀（模拟 kill -9）：跳过一切清理，进程立即终止
    os._exit(9)

asyncio.run(main())
"""


def test_fault_injection_kill9_recovery(monkeypatch):
    """子进程跑崩溃现场 → 强杀（os._exit(9)）→ 检查点文件残留 → 重启恢复：
    pending_recovery 命中 + in_flight 重发 + 幂等写工具同内容重发无害（文件内容正确）。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    captured = _spy_append_journal(monkeypatch)

    tmp = tempfile.mkdtemp(prefix="dc_13_kill_")
    script = os.path.join(tmp, "crash_child.py")
    with open(script, "w", encoding="utf-8") as f:
        f.write(_CRASH_SCRIPT)

    
    conv_id = f"kill-{os.getpid()}"
    proc = subprocess.run(
        [sys.executable, script, BACKEND_ROOT, tmp, conv_id],
        capture_output=True, timeout=60,
    )
    assert proc.returncode == 9, \
        f"子进程应以 9 退出（模拟强杀），实际 {proc.returncode}: {proc.stderr.decode(errors='replace')[:300]}"

    
    ckpt = CheckpointManager(tmp, conv_id, _CFG)
    meta = ckpt.read_meta()
    assert meta is not None and meta.get("status") == "running", "崩溃后 meta 应残留 running（未归档）"
    entries = ckpt.read_journal()
    assert any(e.get("status") == "pending" for e in entries), "崩溃现场 journal 应有 pending 声明"

    
    rec = ckpt.pending_recovery()
    assert rec is not None, "重启后应命中 pending recovery"
    assert [i["tool_call_id"] for i in rec["in_flight_list"]] == ["tc-kill"]

    
    mm = MemoryManager(data_dir=tmp)
    st = PipelineStore(mm.conn, mm.conn_lock)
    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ws = _Ws()
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    asyncio.run(step(state, ctx, st))

    
    assert any(e.get("type") == "pipeline_recovered" for e in ws.sent), "应 emit pipeline_recovered"
    events = [e for e in ws.sent if e.get("type") == "tool_event"]
    assert any("崩溃恢复" in (e.get("message") or "") for e in events), "应 emit 重发 tool_event"
    
    target = os.path.join(tmp, "kill.txt")
    assert os.path.exists(target), "崩溃前已写文件 + 恢复重发后文件应存在"
    with open(target, encoding="utf-8") as f:
        assert f.read() == "boom\n", "幂等写工具同内容重发无害（内容正确）"
    
    done = [e for e in captured if e.get("status") == "done" and e.get("tool_call_id") == "tc-kill"]
    assert done, "重发结果应回填 journal（status=done）"




@pytest.mark.asyncio
async def test_in_flight_resend_async_style(env):
    """新式 async 测试（@pytest.mark.asyncio）：复用 conftest env fixture——
    与既有手动 asyncio.run 风格等价，验证 P2-6 基建可用（崩溃现场恢复重发）。"""
    from backend.orchestration.checkpoint import CheckpointManager
    from backend.orchestration.fsm import FsmContext, step
    from backend.orchestration.state import PipelineState
    from backend.orchestration.store import PipelineStore

    mm, st, ws, tmp = env
    conv = mm.create_conversation()
    conv_id = conv["id"]
    _make_crash_checkpoint(tmp, conv_id)

    state = st.load(conv_id) or PipelineState(conv_id=conv_id)
    ctx = FsmContext(websocket=ws, memory=mm, llm_manager=_DoneLLM(), config=_CFG,
                     conv_id=conv_id, user_message="继续", workspace=tmp)
    await step(state, ctx, st)

    assert any(e.get("type") == "pipeline_recovered" for e in ws.sent), "应 emit pipeline_recovered"
    target = os.path.join(tmp, "out.txt")
    assert os.path.exists(target), "in_flight 工具应被重发执行（async 风格）"
