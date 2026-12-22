"""12 号设计 §7.2 委派机制优化测试（防重复委派/协调返工/上下文重复）。

① 委派工具可见性控制：深度达上限 → delegate 从工具集剔除（源头防重复委派）
② 失败处理：父模型自决（首次失败回传证据+警告）；同意图累计 2 次 → 阻塞换方法
③ 子任务结果引用：transcript 落库 + read_subtask_result 分页读取
④ unverified 标注：失败/未完成交付签核 → [unverified] 前缀
"""
import asyncio
import json
import os
import sys
from types import SimpleNamespace

import pytest




def test_delegate_hidden_at_depth_limit(monkeypatch):
    """深度达上限（DEEP_LIMIT=2）→ delegate 从工具集剔除。"""
    from backend.tools.subtask_tool import _all_tools_schemas
    from backend.orchestration.delegate import delegate_depth_var, DEEP_LIMIT
    from backend.tools.base import strip_tool_prefix

    names_0 = [strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas(include_delegate=True)]
    assert "delegate" in names_0, "深度 0（大哥）应可见 delegate"

    tok = delegate_depth_var.set(DEEP_LIMIT)
    try:
        names_2 = [strip_tool_prefix(s["function"]["name"]) for s in _all_tools_schemas(include_delegate=True)]
    finally:
        delegate_depth_var.reset(tok)
    assert "delegate" not in names_2, "深度达上限 → delegate 应被剔除（模型看不到）"
    assert "file_read" in names_2, "其余工具不受影响"


def test_all_tools_schemas_no_private_traversal(monkeypatch):
    """13 号 D5：_all_tools_schemas 走公开 API（list_openai_schemas），不直闯 _tools。"""
    import backend.tools.subtask_tool as st
    from backend.tools import tool_registry

    calls = []
    orig = tool_registry.list_openai_schemas

    def _spy(*a, **kw):
        calls.append(a)
        return orig(*a, **kw)

    monkeypatch.setattr(tool_registry, "list_openai_schemas", _spy)
    schemas = st._all_tools_schemas(include_delegate=False)
    assert calls, "应经由 list_openai_schemas 公开 API"
    assert schemas




def test_delegate_first_failure_returns_evidence_warning():
    """首次失败：回传失败原因 + 不盲重跑警告（父模型自决）。"""
    from backend.orchestration.delegate import run_delegate
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="d1")

    class _FakeTool:
        async def execute(self, **kw):
            return SimpleNamespace(success=False, message="LLM 调用超时", data=None)

    import backend.tools.subtask_tool as st_mod
    orig = st_mod.SubtaskTool
    st_mod.SubtaskTool = _FakeTool
    try:
        res = asyncio.run(run_delegate(
            state,
            SimpleNamespace(user_message="帮我调研 X", workspace="", websocket=None),
            {"goal": "调研 X", "role": "worker", "known": [], "unknown": [], "context_brief": ""},
        ))
    finally:
        st_mod.SubtaskTool = orig

    assert res["success"] is False
    assert res["summary"].startswith("[unverified]")
    assert "不要不检查" in res["summary"] or "先看证据" in res["summary"]
    assert res["guard_info"]["reason"] == "delegate_failed"
    
    assert "last_delegate_goal" not in state.anchor_stats


def test_delegate_second_failure_blocks_retry():
    """同意图累计失败 2 次 → 阻塞 + 换方法提示（DS-R repeat_failure_guard 哲学）。"""
    from backend.orchestration.delegate import run_delegate
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="d2")

    class _FakeTool:
        async def execute(self, **kw):
            return SimpleNamespace(success=False, message="执行失败", data=None)

    import backend.tools.subtask_tool as st_mod
    orig = st_mod.SubtaskTool
    st_mod.SubtaskTool = _FakeTool
    try:
        args = {"goal": "调研 X", "role": "worker", "known": [], "unknown": [], "context_brief": ""}
        asyncio.run(run_delegate(state, SimpleNamespace(user_message="x", workspace="", websocket=None), args))
        res2 = asyncio.run(run_delegate(state, SimpleNamespace(user_message="x", workspace="", websocket=None), args))
    finally:
        st_mod.SubtaskTool = orig

    assert res2["success"] is False
    assert res2["guard_info"]["reason"] == "repeat_failure_blocked"
    assert "换方法" in res2["summary"]
    
    assert state.anchor_stats.get("delegate_fail_worker:调研 X") == 2
    assert "delegate_fail_worker" not in state.anchor_stats


def test_delegate_fail_key_is_goal_scoped():
    """不同 goal 的同角色失败不互相累计（12 号 §7.2② 同意图语义）。"""
    from backend.orchestration.delegate import run_delegate
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="d3")

    class _FakeTool:
        async def execute(self, **kw):
            return SimpleNamespace(success=False, message="失败", data=None)

    import backend.tools.subtask_tool as st_mod
    orig = st_mod.SubtaskTool
    st_mod.SubtaskTool = _FakeTool
    try:
        for goal in ("调研 X", "调研 Y"):
            args = {"goal": goal, "role": "worker", "known": [], "unknown": [], "context_brief": ""}
            asyncio.run(run_delegate(state, SimpleNamespace(user_message="x", workspace="", websocket=None), args))
    finally:
        st_mod.SubtaskTool = orig

    assert state.anchor_stats.get("delegate_fail_worker:调研 X") == 1
    assert state.anchor_stats.get("delegate_fail_worker:调研 Y") == 1
    assert "delegate_fail_worker" not in state.anchor_stats


def test_delegate_goal_fail_key_cross_role_block():
    """跨 role 阻塞计数（review should-fix，2026-08-10）：换 role 不能绕过同 goal 硬收敛。"""
    from backend.orchestration.delegate import DELEGATE_FAIL_LIMIT, run_delegate
    from backend.orchestration.state import PipelineState

    state = PipelineState(conv_id="d4")

    class _FakeTool:
        async def execute(self, **kw):
            return SimpleNamespace(success=False, message="失败", data=None)

    import backend.tools.subtask_tool as st_mod
    orig = st_mod.SubtaskTool
    st_mod.SubtaskTool = _FakeTool
    try:
        ctx = SimpleNamespace(user_message="x", workspace="", websocket=None)
        for role in ("worker", "worker", "expert"):  
            args = {"goal": "调研 X", "role": role, "known": [], "unknown": [], "context_brief": ""}
            res = asyncio.run(run_delegate(state, ctx, args))
            if role != "expert":
                assert res["success"] is False
    finally:
        st_mod.SubtaskTool = orig

    
    assert state.anchor_stats.get("delegate_fail_goal:调研 X") == DELEGATE_FAIL_LIMIT
    
    res4 = None
    st_mod.SubtaskTool = _FakeTool
    try:
        args = {"goal": "调研 X", "role": "worker", "known": [], "unknown": [], "context_brief": ""}
        res4 = asyncio.run(run_delegate(state, SimpleNamespace(user_message="x", workspace="", websocket=None), args))
    finally:
        st_mod.SubtaskTool = orig
    assert res4["success"] is False
    assert res4["guard_info"]["reason"] == "hard_converge"




def test_subtask_transcript_persist_and_paged_read(monkeypatch, tmp_path):
    """成功委派 → transcript 落库；read_subtask_result 按字节偏移分页读取。"""
    import backend.config as config_mod
    from backend.tools.subtask_tool import ReadSubtaskResultTool, SubtaskTool
    from backend.orchestration.state import PipelineState

    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))

    
    class _FakeMemory:
        def get_messages(self, conv_id):
            return [
                {"role": "user", "content": "goal", "source": "subtask"},
                {"role": "assistant", "content": "调研结论：" + "很详细的内容" * 300, "source": "subtask"},
            ]

    class _FakeTool:
        async def execute(self, **kw):
            return SimpleNamespace(
                success=True,
                message="ok",
                data={"result": "调研结论", "conv_id": "sub-1", "task_id": "abc123"},
            )

    import backend.tools.subtask_tool as st_mod
    orig_execute = SubtaskTool.execute
    SubtaskTool.execute = _FakeTool().execute
    orig_persist = st_mod._persist_subtask_transcript
    try:
        
        path = st_mod._persist_subtask_transcript("sub-1", "abcd1234ef56", _FakeMemory(), {})
        assert path and os.path.isfile(path)
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()
        assert len(lines) == 2
        assert "调研结论" in lines[1]
    finally:
        SubtaskTool.execute = orig_execute
        st_mod._persist_subtask_transcript = orig_persist

    
    tool = ReadSubtaskResultTool()
    r1 = asyncio.run(tool.execute(ref="abcd1234ef56", offset_bytes=0))
    assert r1.success and "调研结论" in r1.data["content"]
    assert r1.data["next_offset_bytes"] is not None or r1.data["finished"]
    
    mid = r1.data["offset_bytes"] + max(1, len(r1.data["content"].encode("utf-8")) // 2)
    r2 = asyncio.run(tool.execute(ref="abcd1234ef56", offset_bytes=mid))
    assert r2.success
    assert r2.data["offset_bytes"] == mid
    
    r3 = asyncio.run(tool.execute(ref="000000000000", offset_bytes=0))
    assert not r3.success




def test_read_subtask_result_registered_readonly():
    from backend.tools import tool_registry
    t = tool_registry.get("read_subtask_result")
    assert t is not None
    assert "write" not in t.permissions
    schema = t.get_openai_schema()
    from backend.tools.base import strip_tool_prefix

    assert strip_tool_prefix(schema["function"]["name"]) == "read_subtask_result"
    assert "ref" in schema["function"]["parameters"]["properties"]




def test_read_subtask_result_rejects_path_traversal(monkeypatch, tmp_path):
    """ref 必须为 12 位 hex——路径穿越（../、绝对路径）一律拒绝。"""
    from backend.tools.subtask_tool import ReadSubtaskResultTool

    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    tool = ReadSubtaskResultTool()
    for bad in ("../secret", "..\\secret", "C:\\Windows\\x.jsonl", "abc", "abc123", "'", "0" * 13):
        r = asyncio.run(tool.execute(ref=bad, offset_bytes=0))
        assert not r.success, f"ref={bad!r} 应被拒绝"


def test_read_subtask_result_offset_past_end(monkeypatch, tmp_path):
    """offset 超文件大小 → finished=True 直接结束（防无限空翻页）。"""
    from backend.tools.subtask_tool import ReadSubtaskResultTool

    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    d = tmp_path / "subtasks"
    d.mkdir()
    (d / "abcd1234ef56.jsonl").write_text("hello", encoding="utf-8")
    tool = ReadSubtaskResultTool()
    r = asyncio.run(tool.execute(ref="abcd1234ef56", offset_bytes=99999))
    assert r.success
    assert r.data["finished"] is True
    assert r.data["next_offset_bytes"] is None


def test_persist_transcript_0600_permissions(monkeypatch, tmp_path):
    """transcript 落盘权限 0600（含思维链，仅本用户可读）；Windows 无 POSIX 权限模型，跳过断言。"""
    import stat as stat_mod
    from backend.tools.subtask_tool import _persist_subtask_transcript

    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))

    class _FakeMemory:
        def get_messages(self, conv_id):
            return [{"role": "user", "content": "任务内容", "reasoning_content": "思维链"}]

    path = _persist_subtask_transcript("sub-1", "abcd1234ef56", _FakeMemory(), {})
    assert path and os.path.isfile(path)
    if os.name != "nt":  
        mode = stat_mod.S_IMODE(os.stat(path).st_mode)
        assert mode == 0o600, f"文件权限应为 0600，实际 {oct(mode)}"
