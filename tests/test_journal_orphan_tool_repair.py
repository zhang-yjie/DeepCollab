# -*- coding: utf-8 -*-
"""tests/test_journal_orphan_tool_repair.py — journal 回放防「悬空 tool_call_id」。

故障现场（另一台机器 d3773d72 会话）：journal 窗口截断切断「assistant 声明
tool_calls」与「tool 结果」的配对 → 恢复回放出现无声明者的 tool 结果行 →
role_runner 发送前校验报「未知或悬空 tool_call_id」，且坏 journal 反复回放，
表现为消息一直发不出去。覆盖：
1. 回放窗口截断切断协议单元时向前对齐到 assistant 声明行
2. journal 全为 tool 行（无 assistant 行）时窗口不缩，交给上层过滤
3. fsm 回放构建丢弃无声明者的 tool 结果行并计数
4. 端到端恢复：journal 首行为孤儿 tool 行 → recovered_journal 自洽、校验通过
5. 恢复回放自愈：assistant 声明了工具但结果永久缺失 → 补合成失败结果（防「缺少 tool 结果」）
6. 恢复回放自愈：无声明者与重复的 tool 结果行一并丢弃
7. 端到端恢复：in_flight 工具未注册（重发不回填）→ 补结果后配对校验通过
8. 端到端恢复：长时/委派类工具跳过重发并回填失败结果，自愈不触发
9. 缺 id 自愈：声明 id 为空（含完全缺 id 键）→ 合成唯一 id，空 id 结果行按顺序配对，
   工具结果内容不丢
10. 缺 id 且结果永久缺失 → 合成唯一 id 并补失败结果
11. 重复 id 自愈：行内/跨行重复声明 → 后续声明改名，结果行归首个声明，改名项补失败结果
12. 端到端恢复：journal 含空 id 声明 → recovered_journal 通过发送前配对校验
"""
import asyncio

from conftest import _CFG, FakeWs


def _ckpt(tmp, conv_id, limit=60):
    from backend.orchestration.checkpoint import CheckpointManager
    return CheckpointManager(
        tmp, conv_id, {"checkpoint": {"enabled": True, "journal_replay_max_entries": limit}}
    )


def _seed_three_rounds(ckpt):
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "第一轮查证",
        "tool_calls": [{"id": "tc-1", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "tc-1", "name": "file_read",
        "status": "done", "content": "结果1", "success": True,
    })
    ckpt.append_journal({
        "seq": 3, "role": "assistant", "content": "第二轮查证",
        "tool_calls": [{"id": "tc-2", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 4, "role": "tool", "tool_call_id": "tc-2", "name": "file_read",
        "status": "done", "content": "结果2", "success": True,
    })
    ckpt.append_journal({
        "seq": 5, "role": "assistant", "content": "第三轮查证",
        "tool_calls": [{"id": "tc-3", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 6, "role": "tool", "tool_call_id": "tc-3", "name": "file_read", "status": "pending",
    })


def test_replay_window_aligns_to_declaration(tmp_path):
    """回放条数上限落在协议单元中间时，窗口向前扩到声明行（否则 tc-2 结果悬空）。"""
    ckpt = _ckpt(str(tmp_path), "conv-align", limit=3)
    _seed_three_rounds(ckpt)
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    rec = ckpt.pending_recovery()
    assert rec is not None
    assert [e.get("seq") for e in rec["entries"]] == [3, 4, 5, 6], \
        "窗口首行为 tool 结果时应向前扩到其 assistant 声明行"
    assert rec["entries"][0]["role"] == "assistant"
    assert rec["entries_truncated"] is True
    assert [i["tool_call_id"] for i in rec["in_flight_list"]] == ["tc-3"], \
        "in_flight 仍按全量 journal 判定，不受窗口对齐影响"

    from backend.orchestration.fsm import _replay_messages_from_journal

    msgs, dropped = _replay_messages_from_journal(rec["entries"], False)
    assert dropped == 0, "对齐后的窗口内不应再有孤儿结果行"
    assert [m["role"] for m in msgs] == ["assistant", "tool", "assistant"]
    assert [m["tool_call_id"] for m in msgs if m["role"] == "tool"] == ["tc-2"]
    assert msgs[1]["content"] == "结果2"


def test_replay_window_without_declaration_keeps_all(tmp_path):
    """journal 全是 tool 行时向前扩无可扩：返回全部，交由 fsm 回放构建过滤。"""
    ckpt = _ckpt(str(tmp_path), "conv-alltool", limit=2)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    for seq, tc_id in ((1, "tc-a"), (2, "tc-b"), (3, "tc-c")):
        ckpt.append_journal({
            "seq": seq, "role": "tool", "tool_call_id": tc_id, "name": "file_read",
            "status": "done", "content": f"结果{seq}", "success": True,
        })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    rec = ckpt.pending_recovery()
    assert [e.get("seq") for e in rec["entries"]] == [1, 2, 3]
    assert rec["entries_truncated"] is False

    from backend.orchestration.fsm import _replay_messages_from_journal

    msgs, dropped = _replay_messages_from_journal(rec["entries"], False)
    assert msgs == [] and dropped == 3, "无声明者的结果行全部丢弃，避免悬空 tool_call_id"


def test_replay_window_realistic_truncation(tmp_path):
    """贴近生产现场：60 条回放窗口 + 截断正好落在某轮配对中间（d3773d72 故障形态）。"""
    ckpt = _ckpt(str(tmp_path), "conv-real", limit=59)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    seq = 0
    for i in range(1, 36):
        seq += 1
        ckpt.append_journal({
            "seq": seq, "role": "assistant", "content": f"第{i}轮查证",
            "tool_calls": [{"id": f"tc-{i}", "function": {"name": "file_read", "arguments": "{}"}}],
        })
        seq += 1
        ckpt.append_journal({
            "seq": seq, "role": "tool", "tool_call_id": f"tc-{i}", "name": "file_read",
            "status": "done", "content": f"结果{i}", "success": True,
        })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    rec = ckpt.pending_recovery()
    assert len(rec["entries"]) == 60
    assert rec["entries"][0]["role"] == "assistant", "截断落在配对中间时必须向前扩到声明行"
    assert rec["entries"][0]["seq"] == 11, "回放窗口应从第 6 轮 assistant 声明行起"
    assert rec["entries_truncated"] is True

    from backend.orchestration.fsm import _replay_messages_from_journal
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs, dropped = _replay_messages_from_journal(rec["entries"], False)
    assert dropped == 0
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"回放消息应通过工具配对校验：{reason}"


def test_replay_builder_drops_orphan_row():
    """回放构建只保留声明行已出现的 tool 结果，并保留 reasoning_content 规则。"""
    from backend.orchestration.fsm import _replay_messages_from_journal
    from backend.orchestration.role_runner import validate_tool_message_pairs

    entries = [
        {"role": "tool", "tool_call_id": "tc-orphan", "content": "孤儿结果", "status": "done"},
        {"role": "assistant", "content": "查证", "reasoning_content": "先看源码",
         "tool_calls": [{"id": "tc-1", "function": {"name": "file_read", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "tc-1", "content": "结果", "status": "done"},
        {"role": "tool", "tool_call_id": "tc-pending", "content": "", "status": "pending"},
        {"role": "user", "content": "不该进回放"},
    ]
    msgs, dropped = _replay_messages_from_journal(entries, False)

    assert dropped == 1
    assert [m["role"] for m in msgs] == ["assistant", "tool"]
    assert msgs[1]["tool_call_id"] == "tc-1"
    assert msgs[0]["reasoning_content"] == "先看源码"
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, reason


def test_maybe_recover_filters_orphan_tool_row(tmp_path):
    """端到端：journal 首行为孤儿 tool 行（旧版截断残留）→ 恢复回放自洽、校验通过。"""
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext, _maybe_recover_checkpoint
    from backend.orchestration.role_runner import validate_tool_message_pairs
    from backend.orchestration.state import PipelineState

    tmp = str(tmp_path)
    mm = MemoryManager(data_dir=tmp)
    conv_id = "conv-orphan"
    ckpt = _ckpt(tmp, conv_id)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    ckpt.append_journal({
        "seq": 1, "role": "tool", "tool_call_id": "tc-orphan", "name": "file_read",
        "status": "done", "content": "孤儿结果", "success": True,
    })
    ckpt.append_journal({
        "seq": 2, "role": "assistant", "content": "查证中",
        "tool_calls": [{"id": "tc-ok", "function": {"name": "file_read", "arguments": "{}"}}],
    })
    ckpt.append_journal({
        "seq": 3, "role": "tool", "tool_call_id": "tc-ok", "name": "file_read",
        "status": "done", "content": "结果", "success": True,
    })

    ctx = FsmContext(websocket=FakeWs(), memory=mm, llm_manager=None, config=_CFG,
                     conv_id=conv_id, workspace=tmp)
    state = PipelineState(conv_id=conv_id, mode="solo")
    asyncio.run(_maybe_recover_checkpoint(state, ctx))

    msgs = ctx.recovered_journal
    assert msgs, "恢复应回放 journal 条目"
    assert all(m.get("tool_call_id") != "tc-orphan" for m in msgs), "孤儿结果行应被丢弃"
    assert any(m.get("role") == "tool" and m.get("tool_call_id") == "tc-ok" for m in msgs)
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"回放消息应通过工具配对校验：{reason}"


def test_normalize_fills_missing_tool_result():
    """assistant 已声明但结果永久缺失 → 补合成失败结果，插入声明行的结果组末尾。"""
    from backend.orchestration.fsm import _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs = [
        {"role": "assistant", "content": "继续查证", "tool_calls": [
            {"id": "tc-1", "function": {"name": "file_read", "arguments": "{}"}},
            {"id": "tc-gone", "function": {"name": "no_such_tool", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "tc-1", "content": "结果1"},
        {"role": "assistant", "content": "汇报"},
    ]
    bad, bad_reason = validate_tool_message_pairs(msgs)
    assert not bad and "缺少 tool 结果" in bad_reason, "该形态修复前必然报缺结果"

    out, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (0, 1, 0)
    assert [m["role"] for m in out] == ["assistant", "tool", "tool", "assistant"]
    assert [m.get("tool_call_id") for m in out if m["role"] == "tool"] == ["tc-1", "tc-gone"]
    assert out[2]["content"] and "未取得结果" in out[2]["content"]
    ok, reason = validate_tool_message_pairs(out)
    assert ok, f"自愈后应通过工具配对校验：{reason}"


def test_normalize_drops_orphan_and_duplicate_result():
    """无声明者的结果行与同 id 重复结果行一并丢弃，只留首条。"""
    from backend.orchestration.fsm import _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs = [
        {"role": "tool", "tool_call_id": "tc-orphan", "content": "孤儿结果"},
        {"role": "assistant", "content": "查证", "tool_calls": [
            {"id": "tc-1", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "tc-1", "content": "结果1"},
        {"role": "tool", "tool_call_id": "tc-1", "content": "结果1重复"},
    ]
    bad, bad_reason = validate_tool_message_pairs(msgs)
    assert not bad and "未知或悬空" in bad_reason, "该形态修复前必然报悬空 tool_call_id"

    out, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (2, 0, 0)
    assert [m["role"] for m in out] == ["assistant", "tool"]
    assert out[1]["content"] == "结果1"
    ok, reason = validate_tool_message_pairs(out)
    assert ok, f"自愈后应通过工具配对校验：{reason}"

    dup_only = [
        {"role": "assistant", "content": "查证", "tool_calls": [
            {"id": "tc-2", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "tc-2", "content": "结果2"},
        {"role": "tool", "tool_call_id": "tc-2", "content": "结果2重复"},
    ]
    bad2, bad2_reason = validate_tool_message_pairs(dup_only)
    assert not bad2 and "重复 tool 结果" in bad2_reason, "重复结果行修复前必然报重复"
    out2, dropped2, filled2, repaired2 = _normalize_recovered_pairs(dup_only)
    assert (dropped2, filled2, repaired2) == (1, 0, 0)
    ok2, reason2 = validate_tool_message_pairs(out2)
    assert ok2, f"去重后应通过工具配对校验：{reason2}"


def _recover_ctx(tmp, conv_id):
    from backend.memory.store import MemoryManager
    from backend.orchestration.fsm import FsmContext
    from backend.orchestration.state import PipelineState

    ctx = FsmContext(websocket=FakeWs(), memory=MemoryManager(data_dir=tmp), llm_manager=None,
                     config=_CFG, conv_id=conv_id, workspace=tmp)
    return ctx, PipelineState(conv_id=conv_id, mode="solo")


def test_maybe_recover_fills_result_for_unregistered_tool(tmp_path):
    """in_flight 工具未注册 → 重发不回填 → 自愈补失败结果，恢复后配对校验通过。"""
    from backend.orchestration.fsm import _maybe_recover_checkpoint
    from backend.orchestration.role_runner import validate_tool_message_pairs

    tmp = str(tmp_path)
    conv_id = "conv-unregistered"
    ckpt = _ckpt(tmp, conv_id)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "查证中", "tool_calls": [
            {"id": "tc-gone", "function": {"name": "no_such_tool_xyz", "arguments": "{}"}},
        ],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "tc-gone", "name": "no_such_tool_xyz",
        "status": "pending",
    })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    ctx, state = _recover_ctx(tmp, conv_id)
    asyncio.run(_maybe_recover_checkpoint(state, ctx))

    msgs = ctx.recovered_journal
    assert any(m.get("role") == "assistant" and m.get("tool_calls") for m in msgs)
    results = [m for m in msgs if m.get("role") == "tool" and m.get("tool_call_id") == "tc-gone"]
    assert results, "缺结果的 tool_call_id 应被补齐失败结果"
    assert "未取得结果" in results[0]["content"]
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"恢复后应通过工具配对校验：{reason}"


def test_maybe_recover_non_resendable_tool_backfills(tmp_path):
    """长时/委派类工具 in_flight 跳过重发并回填失败结果，自愈不触发。"""
    from backend.orchestration.fsm import _maybe_recover_checkpoint, _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    tmp = str(tmp_path)
    conv_id = "conv-longtool"
    ckpt = _ckpt(tmp, conv_id)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "读大文件", "tool_calls": [
            {"id": "tc-long", "function": {"name": "read_large_file", "arguments": "{}"}},
        ],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "tc-long", "name": "read_large_file",
        "status": "pending",
    })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    ctx, state = _recover_ctx(tmp, conv_id)
    asyncio.run(_maybe_recover_checkpoint(state, ctx))

    msgs = ctx.recovered_journal
    results = [m for m in msgs if m.get("role") == "tool" and m.get("tool_call_id") == "tc-long"]
    assert results and "跳过重发" in results[0]["content"]
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"恢复后应通过工具配对校验：{reason}"
    _, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (0, 0, 0), "回填正常时自愈不应再改动"


def test_replay_synthesizes_id_for_blank_tool_call_id():
    """模型/网关不回 id：声明 id 为空 + 结果 tool_call_id 为空 → 合成唯一 id 并配对。"""
    from backend.orchestration.fsm import _replay_messages_from_journal
    from backend.orchestration.role_runner import validate_tool_message_pairs

    entries = [
        {"role": "assistant", "content": "查证", "tool_calls": [
            {"id": "", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "", "content": "结果", "status": "done"},
        {"role": "assistant", "content": "汇报"},
    ]
    bad, bad_reason = validate_tool_message_pairs(entries)
    assert not bad and "缺少 id" in bad_reason, "该形态修复前必然报缺 id"

    msgs, dropped = _replay_messages_from_journal(entries, False)
    assert dropped == 0, "有声明者的空 id 结果行应配对而非丢弃"
    cid = msgs[0]["tool_calls"][0]["id"]
    assert cid, "缺 id 的声明应合成唯一 id"
    assert msgs[1]["tool_call_id"] == cid
    assert msgs[1]["content"] == "结果", "工具结果内容应保留"
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"回放后应通过工具配对校验：{reason}"


def test_replay_synthesizes_id_for_absent_id_key():
    """tool_call 完全缺 id 键（网关不回该字段）时回放不抛异常，合成唯一 id 后校验通过。"""
    from backend.orchestration.fsm import _replay_messages_from_journal
    from backend.orchestration.role_runner import validate_tool_message_pairs

    entries = [
        {"role": "assistant", "content": "查证", "tool_calls": [
            {"function": {"name": "file_read", "arguments": "{}"}},
            {"id": "", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "", "content": "结果A", "status": "done"},
        {"role": "tool", "tool_call_id": "", "content": "结果B", "status": "done"},
    ]
    msgs, dropped = _replay_messages_from_journal(entries, False)
    assert dropped == 0
    ids = [tc["id"] for tc in msgs[0]["tool_calls"]]
    assert all(ids) and len(set(ids)) == 2, "两个缺 id 的声明应各自合成唯一 id"
    assert [m["tool_call_id"] for m in msgs[1:]] == ids, "空 id 结果行按顺序配对"
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"回放后应通过工具配对校验：{reason}"


def test_normalize_synthesizes_id_and_fills_missing_result():
    """缺 id 且无结果：规范化合成唯一 id 并补失败结果，模型可见「未取得结果」。"""
    from backend.orchestration.fsm import _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs = [
        {"role": "assistant", "content": "查证", "tool_calls": [
            {"function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "assistant", "content": "汇报"},
    ]
    bad, bad_reason = validate_tool_message_pairs(msgs)
    assert not bad and "缺少 id" in bad_reason, "该形态修复前必然报缺 id"

    out, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (0, 1, 1)
    cid = out[0]["tool_calls"][0]["id"]
    assert cid
    assert out[1]["tool_call_id"] == cid
    assert "未取得结果" in out[1]["content"]
    ok, reason = validate_tool_message_pairs(out)
    assert ok, f"自愈后应通过工具配对校验：{reason}"


def test_normalize_renames_duplicate_id_in_same_row():
    """同一 assistant 行内两个 tool_call 同 id：后续项改名，结果行归首个声明。"""
    from backend.orchestration.fsm import _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs = [
        {"role": "assistant", "content": "并行查证", "tool_calls": [
            {"id": "dup", "function": {"name": "file_read", "arguments": "{\"path\": \"a\"}"}},
            {"id": "dup", "function": {"name": "file_read", "arguments": "{\"path\": \"b\"}"}},
        ]},
        {"role": "tool", "tool_call_id": "dup", "content": "结果A"},
    ]
    bad, bad_reason = validate_tool_message_pairs(msgs)
    assert not bad and "重复 tool_call_id" in bad_reason, "该形态修复前必然报重复 id"

    out, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (0, 1, 1)
    ids = [tc["id"] for tc in out[0]["tool_calls"]]
    assert ids[0] == "dup" and ids[1] != "dup", "首个声明保留原 id，后续重复项改名"
    assert [m["tool_call_id"] for m in out if m["role"] == "tool"] == ["dup", ids[1]]
    assert out[1]["content"] == "结果A"
    ok, reason = validate_tool_message_pairs(out)
    assert ok, f"自愈后应通过工具配对校验：{reason}"


def test_normalize_renames_duplicate_id_across_rows():
    """两条 assistant 行声明同一 id（模型重复输出）：后续声明改名并补失败结果。"""
    from backend.orchestration.fsm import _normalize_recovered_pairs
    from backend.orchestration.role_runner import validate_tool_message_pairs

    msgs = [
        {"role": "assistant", "content": "第一次", "tool_calls": [
            {"id": "dup", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "dup", "content": "结果"},
        {"role": "assistant", "content": "第二次", "tool_calls": [
            {"id": "dup", "function": {"name": "file_read", "arguments": "{}"}},
        ]},
    ]
    bad, bad_reason = validate_tool_message_pairs(msgs)
    assert not bad and "重复 tool_call_id" in bad_reason

    out, dropped, filled, repaired = _normalize_recovered_pairs(msgs)
    assert (dropped, filled, repaired) == (0, 1, 1)
    new_id = out[2]["tool_calls"][0]["id"]
    assert new_id != "dup"
    assert [m["role"] for m in out] == ["assistant", "tool", "assistant", "tool"]
    assert out[3]["tool_call_id"] == new_id and "未取得结果" in out[3]["content"]
    ok, reason = validate_tool_message_pairs(out)
    assert ok, f"自愈后应通过工具配对校验：{reason}"


def test_maybe_recover_synthesizes_blank_tool_call_id(tmp_path):
    """端到端：journal 里声明 id 为空（网关不回 id）→ 恢复后 id 非空且配对校验通过。"""
    from backend.orchestration.fsm import _maybe_recover_checkpoint
    from backend.orchestration.role_runner import validate_tool_message_pairs

    tmp = str(tmp_path)
    conv_id = "conv-blank-id"
    ckpt = _ckpt(tmp, conv_id)
    ckpt.mark_started(turn=1, mode="solo", token_total=0)
    ckpt.append_journal({
        "seq": 1, "role": "assistant", "content": "查证中", "tool_calls": [
            {"id": "", "function": {"name": "file_read", "arguments": "{}"}},
        ],
    })
    ckpt.append_journal({
        "seq": 2, "role": "tool", "tool_call_id": "", "name": "file_read",
        "status": "done", "content": "结果", "success": True,
    })
    ckpt.finish("interrupted", reason="llm_error", keep_journal=True)

    ctx, state = _recover_ctx(tmp, conv_id)
    asyncio.run(_maybe_recover_checkpoint(state, ctx))

    msgs = ctx.recovered_journal
    decl = [m for m in msgs if m.get("role") == "assistant" and m.get("tool_calls")]
    assert decl and decl[0]["tool_calls"][0]["id"], "缺 id 的声明应被合成唯一 id"
    cid = decl[0]["tool_calls"][0]["id"]
    assert [m["tool_call_id"] for m in msgs if m.get("role") == "tool"] == [cid]
    ok, reason = validate_tool_message_pairs(msgs)
    assert ok, f"恢复后应通过工具配对校验：{reason}"
