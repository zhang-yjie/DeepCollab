# -*- coding: utf-8 -*-
"""v3.86 子会话延期申请与续跑（resume）机制。

覆盖：
1. _extract_json_obj / _persist_subtask_state 机械层
2. resume 参数校验（非法 task_id / 状态缺失 / 续跑次数上限）
3. extension_request 信封在 _task_tool_result / _maybe_extension 原样透传（不误判契约失败）
4. 语义工具 schema 含 timeout_s / resume，调用时透传给 SubtaskTool
5. 预算到点：_stream_subtask 返回延期申请而非 wait_for 硬取消

单测纯机械 / FakeLLM，0 真实 LLM 调用。
"""

import asyncio
import json
import os
import sys
import tempfile

import pytest

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "permission_mode": "ask",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "subtask": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300, "subtask_resume_max": 5},
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class FakeLLM:
    """子会话 LLM：首次返回 file_read 工具调用（进入工具循环），后续返回纯文本。"""

    def __init__(self, delay: float = 0):
        self.calls = 0
        self.delay = delay

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("reasoning_start", "")
            yield ("reasoning", "先读文件")
            yield ("reasoning_end", "")
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "call_1", "type": "function",
                "function": {"name": "file_read", "arguments": "{\"path\": \"not_exist.txt\"}"},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "任务结果摘要")
            yield ("usage", usage)


def _env(cfg=None, llm=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_ext_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm or FakeLLM(), memory=mm,
        config=cfg or json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws


def test_extract_json_obj():
    from backend.tools.subtask_tool import _extract_json_obj

    assert _extract_json_obj('```json\n{"status": "running"}\n```') == {"status": "running"}
    assert _extract_json_obj('正文 {"status": "blocked", "reason": "x"} 尾巴')["status"] == "blocked"
    assert _extract_json_obj("没有 JSON") is None
    assert _extract_json_obj("") is None


def test_persist_subtask_state_roundtrip(monkeypatch, tmp_path):
    from backend.tools.subtask_tool import _persist_subtask_state

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    path = _persist_subtask_state("aabbccddeeff", msgs, 3)
    assert path and os.path.isfile(path)
    with open(path, "r", encoding="utf-8") as f:
        state = json.load(f)
    assert state["messages"] == msgs
    assert state["iter"] == 3


def test_task_tool_result_passthrough_extension():
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import _task_tool_result

    r = ToolResult(
        success=False,
        message="子会话申请延期（running）：任务大",
        data={
            "status": "extension_request",
            "extension_status": "running",
            "extension_reason": "任务大",
            "progress": "已读 3 个文件",
            "estimate_s": 120,
            "conv_id": "conv-1",
            "task_id": "aabbccddeeff",
            "result": "",
        },
    )
    out = _task_tool_result("implement_change", "worker", r)
    assert not out.success
    assert out.data["status"] == "extension_request"
    assert out.data["conv_id"] == "conv-1"
    assert out.data["task_id"] == "aabbccddeeff"
    assert "invalid_output_contract" not in out.data.get("errors", [])


def test_maybe_extension():
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import _maybe_extension

    ext = ToolResult(success=False, message="申请延期", data={"status": "extension_request", "conv_id": "c"})
    assert _maybe_extension(ext) is not None
    normal = ToolResult(success=True, message="ok", data={"status": "completed"})
    assert _maybe_extension(normal) is None


def test_semantic_tool_schema_has_timeout_resume():
    from backend.tools.semantic_tasks import (
        InspectCodeTool, ImplementChangeTool, RunVerificationTool, BatchRunTool,
        PlanReviewTool, DownloadFileTool,
    )

    for tool in (InspectCodeTool(), ImplementChangeTool(), RunVerificationTool(),
                 BatchRunTool(), PlanReviewTool(), DownloadFileTool()):
        props = tool.get_openai_schema()["function"]["parameters"]["properties"]
        assert "timeout_s" in props, f"{tool.name} schema 缺 timeout_s"
        assert "resume" in props, f"{tool.name} schema 缺 resume"


def test_semantic_tool_passes_timeout_resume(monkeypatch):
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import ImplementChangeTool

    captured = {}

    async def _fake_execute(self, **kwargs):
        captured.update(kwargs)
        envelope = json.dumps({
            "status": "completed", "summary": "ok", "artifacts": [],
            "changed_files": [{"path": "a.py", "change": "modified", "verified": True}],
            "evidence": [{"kind": "file", "detail": "ok", "source": "a.py:1"}],
            "errors": [], "next_action": "",
        })
        return ToolResult(success=True, message="ok", data={"result": envelope})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    r = asyncio.run(ImplementChangeTool().execute(
        goal="改", scope=["a.py"], acceptance=["测试通过"],
        method=["读文件", "修改", "核查"],
        timeout_s=60,
        resume={"conv_id": "conv-1", "task_id": "aabbccddeeff"},
    ))
    assert r.success
    assert captured["timeout_s"] == 60
    assert captured["resume"] == {"conv_id": "conv-1", "task_id": "aabbccddeeff"}


def test_resume_invalid_task_id():
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "conv-1", "task_id": "bad!task"},
    ))
    assert not r.success and "非法" in r.message


def test_resume_missing_state_file():
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r.success and "续跑状态不存在" in r.message


def test_resume_max_reached(monkeypatch, tmp_path):
    """续跑上限：v2 状态文件下 resume_count 达到 guards.subtask_resume_max 仍拒绝续跑。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": 2,
            "task_id": "aabbccddeeff",
            "conv_id": "abcdef00-1234-5678-9abc-def012345678",
            "messages": [{"role": "user", "content": "原任务"}],
            "iter": 10,
            "status": "failed",
            "resumable": True,
            "resume_count": 5,
            "revision": 5,
            "updated_at": 1.0,
        }, f, ensure_ascii=False)
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r.success and "续跑次数已达上限" in r.message


def test_budget_exceed_returns_extension_request():
    """预算到点：返回 extension_request 信封（status/原因/进度/conv_id/task_id），不硬取消。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env(llm=FakeLLM(delay=0.05))
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="执行任务",
        timeout_s=0.02,
    ))
    assert not r.success
    assert r.data["status"] == "extension_request"
    assert r.data["extension_status"] in ("running", "blocked")
    assert r.data["conv_id"]
    assert r.data["task_id"]
    assert r.data["estimate_s"] >= 0


def test_outer_wait_for_timeout_persists_checkpoint(monkeypatch, tmp_path):
    """N1：外层 wait_for 兜底超时路径——先落盘检查点（status=interrupted）且返回 resumable=true。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))

    async def _fake_wait_for(coro, timeout, *a, **kw):
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", _fake_wait_for)
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="长编译任务", execution_timeout_s=60))
    assert not r.success
    assert "超时" in (r.message or "")
    assert r.data.get("resumable") is True
    assert r.data.get("resume_reason") or "超时" in (r.data.get("resume_reason") or "")
    sp = os.path.join(str(tmp_path), "subtasks", f"{r.data['task_id']}.state.json")
    assert os.path.isfile(sp), "外层超时路径必须落盘检查点"
    with open(sp, "r", encoding="utf-8") as f:
        state = json.load(f)
    assert state["schema_version"] == 2
    assert state["status"] == "interrupted"
    assert state["resumable"] is True
    assert state["messages"], "检查点应包含可恢复的消息序列"


def test_resume_v1_state_without_schema_version(monkeypatch, tmp_path):
    """N2：旧版 state.json（无 schema_version）——按 v1 语义处理（可续跑，不报损坏）。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env(llm=FakeLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({
            "messages": [{"role": "user", "content": "原任务（v1 格式）"}],
            "iter": 3,
            "updated_at": 1.0,
        }, f, ensure_ascii=False)
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert r.success, f"v1 状态应按旧语义可续跑: {r.message}"
    assert r.data.get("resumable") is False, "完成后不可恢复"


def test_resume_v2_running_state_rejected(monkeypatch, tmp_path):
    """N3：status=running（v2）的并发续跑请求返回 task_in_progress。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": 2,
            "task_id": "aabbccddeeff",
            "conv_id": "abcdef00-1234-5678-9abc-def012345678",
            "messages": [{"role": "user", "content": "执行中"}],
            "iter": 2,
            "status": "running",
            "resumable": True,
            "resume_count": 1,
            "revision": 3,
            "updated_at": 1.0,
        }, f, ensure_ascii=False)
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r.success
    assert "task_in_progress" in (r.message or "")


def test_resume_v2_completed_state_rejected(monkeypatch, tmp_path):
    """completed（v2）不可恢复：返回明确拒绝。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": 2,
            "task_id": "aabbccddeeff",
            "conv_id": "abcdef00-1234-5678-9abc-def012345678",
            "messages": [{"role": "user", "content": "x"}],
            "iter": 1,
            "status": "completed",
            "resumable": False,
            "resume_count": 1,
            "revision": 5,
            "updated_at": 1.0,
        }, f, ensure_ascii=False)
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r.success
    assert "不可恢复" in (r.message or "")


def test_resume_v2_resume_count_explicit(monkeypatch, tmp_path):
    """v2 状态文件下 resume_count 显式生效（替代 _RESUME_MARKER 扫描）。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env(llm=FakeLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({
            "schema_version": 2,
            "task_id": "aabbccddeeff",
            "conv_id": "abcdef00-1234-5678-9abc-def012345678",
            "messages": [{"role": "user", "content": "x"}],
            "iter": 1,
            "status": "failed",
            "resumable": True,
            "resume_count": 4,
            "revision": 5,
            "updated_at": 1.0,
        }, f, ensure_ascii=False)
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert r.success
    # 续跑完成后落盘：resume_count 应为 5（4+1），status=completed
    with open(os.path.join(d, "aabbccddeeff.state.json"), "r", encoding="utf-8") as f:
        state = json.load(f)
    assert state["resume_count"] == 5
    assert state["status"] == "completed"
    assert state["resumable"] is False


def test_state_corrupt_rejected_stably(monkeypatch, tmp_path):
    """损坏/未知版本 state.json：稳定报 state_corrupt，不新建子会话冒充恢复。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = os.path.join(str(tmp_path), "subtasks")
    os.makedirs(d, exist_ok=True)
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        f.write("{not valid json")
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r.success and "state_corrupt" in (r.message or "")
    # schema_version=99 未知版本同样拒绝
    with open(os.path.join(d, "aabbccddeeff.state.json"), "w", encoding="utf-8") as f:
        json.dump({"schema_version": 99, "messages": [{"role": "user", "content": "x"}]}, f)
    r2 = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="x",
        resume={"conv_id": "abcdef00-1234-5678-9abc-def012345678", "task_id": "aabbccddeeff"},
    ))
    assert not r2.success and "state_corrupt" in (r2.message or "")


def test_contract_failed_is_resumable_and_keeps_original_request(monkeypatch, tmp_path):
    from backend.tools.subtask_tool import SubtaskTool

    class FailedLLM:
        async def stream_chat_with_tools(self, **kwargs):
            yield ("text", json.dumps({
                "status": "failed", "summary": "not done", "cases": [],
                "changed_files": [], "evidence": [], "errors": ["x"],
            }))

    _env(llm=FailedLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    original = {"tool_name": "debug_test", "cases": [{"id": "1"}], "scope": ["a.py"], "method": ["run"], "step_ids": [2]}
    result = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x", output_contract="json", original_request=original,
        write_scope=["a.py"], execution_timeout_s=60,
    ))
    assert result.success and result.data["resumable"] is True
    state_path = tmp_path / "subtasks" / f"{result.data['task_id']}.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "failed" and state["original_request"] == original


def test_resume_identity_and_request_change_rejected(monkeypatch, tmp_path):
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    directory = tmp_path / "subtasks"
    directory.mkdir()
    state = {
        "schema_version": 2, "task_id": "aabbccddeeff",
        "conv_id": "abcdef00-1234-5678-9abc-def012345678",
        "messages": [{"role": "user", "content": "x"}], "iter": 1,
        "status": "failed", "resumable": True, "resume_count": 0, "revision": 1,
        "original_request": {"tool_name": "debug_test", "scope": ["a.py"]},
    }
    (directory / "aabbccddeeff.state.json").write_text(json.dumps(state), encoding="utf-8")
    wrong_conv = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x", resume={"conv_id": "11111111-1111-1111-1111-111111111111", "task_id": "aabbccddeeff"},
        original_request={"tool_name": "debug_test"},
    ))
    assert not wrong_conv.success and "身份不匹配" in wrong_conv.message
    changed_scope = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x", resume={"conv_id": state["conv_id"], "task_id": "aabbccddeeff"},
        original_request={"tool_name": "debug_test", "scope": ["b.py"]},
    ))
    assert not changed_scope.success and "resume_request_changed:scope" in changed_scope.message


def test_failed_terminal_is_resumable(monkeypatch, tmp_path):
    """失败终态（result 为空）落盘 status=failed + resumable=true，返回携带恢复信息。"""
    from backend.tools.subtask_tool import SubtaskTool

    class BoomLLM:
        async def stream_chat_with_tools(self, *a, **kw):
            raise RuntimeError("模拟 LLM 流式异常")
            yield

    _env(llm=BoomLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="x"))
    assert not r.success
    assert "流式错误" in (r.message or "") or "异常" in (r.message or "")
    d = os.path.join(str(tmp_path), "subtasks")
    sp = os.path.join(d, f"{r.data['task_id']}.state.json")
    with open(sp, "r", encoding="utf-8") as f:
        state = json.load(f)
    assert state["status"] == "failed"
    assert state["resumable"] is True
    assert r.data.get("resumable") is True
    assert r.data.get("resume_count") is not None


def test_heartbeat_events_and_finished_gate():
    """N5：机械心跳字段齐全 + event_seq 单调；终态（hb_finished.set）后不再发进度事件。"""
    from backend.tools.subtask_tool import SubtaskTool

    ws = _env()
    hb_state = {"iter": 3, "last_tool": "apply_patch", "last_tool_status": "done", "seq": 0}
    hb_finished = asyncio.Event()
    tool = SubtaskTool()

    async def _run():
        t0 = __import__("time").monotonic()
        task = asyncio.create_task(
            tool._heartbeat_runner(ws, "task-1", "conv-1", hb_state, hb_finished,
                                   interval_s=0.1, execution_timeout_s=1800, t0=t0)
        )
        await asyncio.sleep(2.3)
        return task

    task = asyncio.run(_run())
    progress = [p for p in ws.sent if p.get("type") == "subtask_progress"]
    assert progress, "应至少产生一条 subtask_progress"
    seqs = [p["event_seq"] for p in progress]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs), "event_seq 必须全局单调"
    first = progress[0]
    for key in ("started_at", "iteration", "last_tool", "last_tool_status", "elapsed_s",
                "execution_timeout_s", "event_seq"):
        assert key in first, f"心跳事件缺少字段 {key}"
    assert first["iteration"] == 3
    assert first["last_tool"] == "apply_patch"

    async def _stop_and_check():
        hb_finished.set()
        task.cancel()
        try:
            await asyncio.wait_for(task, timeout=5)
        except (asyncio.CancelledError, Exception):
            pass
        n_before = len(ws.sent)
        await asyncio.sleep(1.5)
        progress_after = [p for p in ws.sent[n_before:] if p.get("type") == "subtask_progress"]
        assert not progress_after, "终态后禁止再发 subtask_progress（迟到心跳被 finished_event 拦截）"

    asyncio.run(_stop_and_check())


def test_execution_timeout_s_budget_exhausted():
    """execution_timeout_s 生效：预算耗尽仍走收尾轮 extension_request（不硬取消）。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env(llm=FakeLLM(delay=0.05))
    r = asyncio.run(SubtaskTool().execute(
        role="subtask", goal="执行任务",
        execution_timeout_s=0.02,
    ))
    assert not r.success
    assert r.data["status"] == "extension_request"
    assert r.data["extension_status"] in ("running", "blocked")
    assert r.data.get("resumable") is True


def test_debug_test_interval_s_maps_progress_only(monkeypatch):
    """N6：debug_test 传旧 interval_s → 仅映射 progress_interval_s，执行预算不受影响。"""
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import DebugTestTool

    captured = {}

    async def _fake_execute(self, **kwargs):
        captured.update(kwargs)
        envelope = json.dumps({
            "status": "completed", "summary": "ok",
            "cases": [{"id": "1", "passed": True, "evidence": "pytest -q 通过"}],
            "errors": [],
        })
        return ToolResult(success=True, message="ok", data={"result": envelope})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    r = asyncio.run(DebugTestTool().execute(
        cases=[{"description": "用例1"}],
        scope=["a.py"],
        method=["跑测试"],
        interval_s=60,
    ))
    assert r.success
    assert captured["progress_interval_s"] == 60, "旧 interval_s 应映射为 progress_interval_s"
    assert captured["execution_timeout_s"] == 1800, "interval_s 不得改变执行预算（默认 1800）"
    assert "timeout_s" not in captured


def test_debug_test_execution_timeout_forwarded(monkeypatch):
    """execution_timeout_s 显式传递到 SubtaskTool。"""
    from backend.tools.base import ToolResult
    from backend.tools.semantic_tasks import DebugTestTool

    captured = {}

    async def _fake_execute(self, **kwargs):
        captured.update(kwargs)
        envelope = json.dumps({
            "status": "completed", "summary": "ok",
            "cases": [{"id": "1", "passed": True, "evidence": "pytest -q 通过"}],
            "errors": [],
        })
        return ToolResult(success=True, message="ok", data={"result": envelope})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake_execute)
    r = asyncio.run(DebugTestTool().execute(
        cases=[{"description": "用例1"}],
        scope=["a.py"],
        method=["跑测试"],
        execution_timeout_s=3600,
    ))
    assert r.success
    assert captured["execution_timeout_s"] == 3600


class PartialThenDoneLLM:
    """第一次调用返回 partial 契约（无工具调用），后续调用返回 completed 契约。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, *a, **kw):
        self.calls += 1
        yield ("usage", {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8})
        if self.calls == 1:
            yield ("text", json.dumps({
                "status": "partial", "summary": "部分用例通过",
                "cases": [{"id": "1", "description": "用例1", "passed": False, "evidence": ""}],
                "changed_files": [], "evidence": [], "errors": ["用例2 未跑"],
            }))
        else:
            yield ("text", json.dumps({
                "status": "completed", "summary": "全部通过",
                "cases": [{"id": "1", "description": "用例1", "passed": True, "evidence": "pytest -q 退出码 0"}],
                "changed_files": [], "evidence": [{"kind": "command", "detail": "pytest 通过", "source": "exit 0"}],
                "errors": [],
            }))


class FailThenDoneLLM:
    """第一次调用返回 failed 契约（如实报失败），后续调用返回 completed 契约。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, *a, **kw):
        self.calls += 1
        yield ("usage", {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8})
        if self.calls == 1:
            yield ("text", json.dumps({
                "status": "failed", "summary": "调试失败：卡点在 X",
                "cases": [{"id": "1", "description": "用例1", "passed": False, "evidence": ""}],
                "changed_files": [], "evidence": [], "errors": ["用例1 失败：无法复现"],
            }))
        else:
            yield ("text", json.dumps({
                "status": "completed", "summary": "全部通过",
                "cases": [{"id": "1", "description": "用例1", "passed": True, "evidence": "pytest -q 退出码 0"}],
                "changed_files": [], "evidence": [{"kind": "command", "detail": "pytest 通过", "source": "exit 0"}],
                "errors": [],
            }))


def test_case_2_1_resume_after_partial_restores_same_session(monkeypatch, tmp_path):
    """[2-1] debug_test 返回 partial 后携带原 conv_id/task_id 可恢复同一子会话。"""
    from backend.tools.semantic_tasks import DebugTestTool

    _env(llm=PartialThenDoneLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    r1 = asyncio.run(DebugTestTool().execute(
        cases=[{"id": "1", "description": "用例1"}],
        scope=["a.py"], method=["跑测试"],
    ))
    assert not r1.success
    assert r1.data["status"] == "partial"
    conv_id = r1.data["execution"]["conv_id"]
    task_id = r1.data["execution"]["task_id"]
    assert conv_id and task_id
    assert r1.data["execution"]["resumable"] is True
    state_path = tmp_path / "subtasks" / f"{task_id}.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "partial"
    assert state["resumable"] is True
    assert state["original_request"]["tool_name"] == "debug_test"

    r2 = asyncio.run(DebugTestTool().execute(
        resume={"conv_id": conv_id, "task_id": task_id},
    ))
    assert r2.success, r2.message
    assert r2.data["status"] == "completed"
    assert r2.data["execution"]["conv_id"] == conv_id
    assert r2.data["execution"]["task_id"] == task_id
    state2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert state2["status"] == "completed"
    assert state2["resume_count"] == 1
    joined = "\n".join(str(m.get("content") or "") for m in state2["messages"])
    assert "主模型已批准延期申请" in joined, "续跑注记应追加到原会话消息序列"
    assert "用例1" in joined


def test_case_2_1_resume_after_failed_restores_same_session(monkeypatch, tmp_path):
    """[2-1] debug_test 返回 failed 后携带原 conv_id/task_id 可恢复同一子会话。"""
    from backend.tools.semantic_tasks import DebugTestTool

    _env(llm=FailThenDoneLLM())
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    r1 = asyncio.run(DebugTestTool().execute(
        cases=[{"id": "1", "description": "用例1"}],
        scope=["a.py"], method=["跑测试"],
    ))
    assert not r1.success
    assert r1.data["status"] == "failed"
    conv_id = r1.data["execution"]["conv_id"]
    task_id = r1.data["execution"]["task_id"]
    assert conv_id and task_id
    assert r1.data["execution"]["resumable"] is True
    state_path = tmp_path / "subtasks" / f"{task_id}.state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    assert state["status"] == "failed"
    assert state["resumable"] is True

    r2 = asyncio.run(DebugTestTool().execute(
        resume={"conv_id": conv_id, "task_id": task_id},
    ))
    assert r2.success, r2.message
    assert r2.data["execution"]["conv_id"] == conv_id
    assert r2.data["execution"]["task_id"] == task_id
    state2 = json.loads(state_path.read_text(encoding="utf-8"))
    assert state2["status"] == "completed"
    assert state2["resume_count"] == 1
    joined = "\n".join(str(m.get("content") or "") for m in state2["messages"])
    assert "主模型已批准延期申请" in joined, "续跑注记应追加到原会话消息序列"


def test_case_2_2_resume_forces_original_request_and_rejects_expansion(monkeypatch, tmp_path):
    """[2-2] resume 强制沿用原始 cases/scope/method；扩大 scope 或身份不匹配时拒绝。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    directory = tmp_path / "subtasks"
    directory.mkdir()
    original = {
        "tool_name": "debug_test",
        "cases": [{"id": "1", "description": "用例1"}],
        "scope": ["a.py"],
        "method": ["跑测试"],
        "step_ids": [2],
    }
    state = {
        "schema_version": 2, "task_id": "aabbccddeeff",
        "conv_id": "abcdef00-1234-5678-9abc-def012345678",
        "messages": [{"role": "user", "content": "x"}], "iter": 1,
        "status": "failed", "resumable": True, "resume_count": 0, "revision": 1,
        "original_request": original,
    }
    (directory / "aabbccddeeff.state.json").write_text(json.dumps(state), encoding="utf-8")
    cv = state["conv_id"]
    tid = "aabbccddeeff"

    wrong_conv = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": "11111111-1111-1111-1111-111111111111", "task_id": tid},
        original_request={"tool_name": "debug_test"},
    ))
    assert not wrong_conv.success and "身份不匹配" in wrong_conv.message

    wrong_tool = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": cv, "task_id": tid},
        original_request={"tool_name": "implement_change"},
    ))
    assert not wrong_tool.success and "身份不匹配" in wrong_tool.message

    expanded_scope = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": cv, "task_id": tid},
        original_request={"tool_name": "debug_test", "scope": ["a.py", "b.py"]},
    ))
    assert not expanded_scope.success and "resume_request_changed:scope" in expanded_scope.message

    changed_cases = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": cv, "task_id": tid},
        original_request={"tool_name": "debug_test", "cases": [{"id": "9", "description": "新用例"}]},
    ))
    assert not changed_cases.success and "resume_request_changed:cases" in changed_cases.message

    changed_method = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": cv, "task_id": tid},
        original_request={"tool_name": "debug_test", "method": ["换一种方法"]},
    ))
    assert not changed_method.success and "resume_request_changed:method" in changed_method.message

    resumed = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": cv, "task_id": tid},
        original_request={"tool_name": "debug_test"},
    ))
    assert resumed.success, resumed.message
    assert resumed.data.get("original_request") == original, "续跑必须沿用原始 cases/scope/method"
    st = json.loads((directory / "aabbccddeeff.state.json").read_text(encoding="utf-8"))
    assert st["original_request"] == original
    assert st["resume_count"] == 1


def test_case_2_3_concurrent_resume_only_one_claims(monkeypatch, tmp_path):
    """[2-3] 同一 task 的并发 resume 仅允许一个请求成功 claim。"""
    from backend.tools.subtask_tool import _claim_subtask_resume

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    directory = tmp_path / "subtasks"
    directory.mkdir()
    state = {
        "schema_version": 2, "task_id": "aabbccddeeff",
        "conv_id": "abcdef00-1234-5678-9abc-def012345678",
        "messages": [{"role": "user", "content": "x"}], "iter": 1,
        "status": "failed", "resumable": True, "resume_count": 0, "revision": 1,
        "original_request": {"tool_name": "debug_test", "scope": ["a.py"]},
    }
    (directory / "aabbccddeeff.state.json").write_text(json.dumps(state), encoding="utf-8")

    async def _run():
        return await asyncio.gather(
            _claim_subtask_resume("aabbccddeeff", state["conv_id"], resume_max=5),
            _claim_subtask_resume("aabbccddeeff", state["conv_id"], resume_max=5),
        )

    results = asyncio.run(_run())
    ok = [r for r in results if r[0] is not None and r[1] == ""]
    rejected = [r for r in results if r[0] is None]
    assert len(ok) == 1, f"并发 resume 仅允许一个 claim 成功: {results}"
    assert len(rejected) == 1
    assert rejected[0][1] == "task_in_progress"
    st = json.loads((directory / "aabbccddeeff.state.json").read_text(encoding="utf-8"))
    assert st["status"] == "running"
    assert st["resume_count"] == 1
    assert st["revision"] == 2


def test_case_2_4_resume_timeout_persists_latest_checkpoint_no_rollback(monkeypatch, tmp_path):
    """[2-4] resume 超时保存最新 checkpoint，不回退覆盖新进度。"""
    from backend.tools.subtask_tool import SubtaskTool

    _env()
    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    directory = tmp_path / "subtasks"
    directory.mkdir()
    prev_msgs = [
        {"role": "user", "content": "第 1 轮消息"},
        {"role": "assistant", "content": "第 2 轮消息（最新进度）"},
    ]
    state = {
        "schema_version": 2, "task_id": "aabbccddeeff",
        "conv_id": "abcdef00-1234-5678-9abc-def012345678",
        "messages": prev_msgs, "iter": 7,
        "status": "failed", "resumable": True, "resume_count": 1, "revision": 9,
        "updated_at": 1.0,
        "original_request": {"tool_name": "debug_test", "scope": ["a.py"], "method": ["跑测试"]},
    }
    (directory / "aabbccddeeff.state.json").write_text(json.dumps(state), encoding="utf-8")

    async def _fake_wait_for(coro, timeout, *a, **kw):
        coro.close()
        raise asyncio.TimeoutError

    monkeypatch.setattr(asyncio, "wait_for", _fake_wait_for)
    r = asyncio.run(SubtaskTool().execute(
        role="worker", goal="x",
        resume={"conv_id": state["conv_id"], "task_id": "aabbccddeeff"},
        original_request={"tool_name": "debug_test"},
        execution_timeout_s=60,
    ))
    assert not r.success
    assert "超时" in (r.message or "")
    assert r.data.get("resumable") is True
    assert r.data.get("resume_count") == 2
    st = json.loads((directory / "aabbccddeeff.state.json").read_text(encoding="utf-8"))
    assert st["status"] == "interrupted"
    assert st["resumable"] is True
    joined = "\n".join(str(m.get("content") or "") for m in st["messages"])
    assert "第 1 轮消息" in joined, "检查点必须保留最新进度消息，不得回退"
    assert "第 2 轮消息（最新进度）" in joined, "检查点必须保留最新进度消息，不得回退"
    assert st["revision"] >= 11, "revision 必须单调递增，不回退"
    assert st["resume_count"] == 2
    assert st["original_request"]["scope"] == ["a.py"]


def _step_done_run(monkeypatch, tmp_path, *, verif_mutation_seq, fake_check, fake_max_seq):
    """构造带 tests + v2 验收记录的 step_done 执行环境，返回 (result, plan_item)。"""
    import asyncio
    from types import SimpleNamespace

    from backend.core.context import fsm_ctx_var, fsm_state_var
    from backend.orchestration.verification import definition_hash
    from backend.tools.plan_tools import StepDoneTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    monkeypatch.setattr(
        "backend.orchestration.verification.check_verification_freshness", fake_check)
    monkeypatch.setattr(
        "backend.orchestration.verification.MutationJournal.max_seq", fake_max_seq)

    item = {
        "id": 1, "step": "实现功能", "tests": ["测试通过"], "done": False,
        "verification": {
            "task_id": "t1", "ref": "r1",
            "definition_hash": "",
            "files": {}, "watch_roots": [str(tmp_path)],
            "mutation_seq": verif_mutation_seq,
            "status": "pending", "verified": False,
        },
    }
    item["verification"]["definition_hash"] = definition_hash(item)
    state = SimpleNamespace(conv_id="c", mode="build", plan_list=[item])
    ctx = SimpleNamespace(websocket=None)
    tok_s = fsm_state_var.set(state)
    tok_c = fsm_ctx_var.set(ctx)
    try:
        result = asyncio.run(StepDoneTool().execute(step_id=1, verify="lint 通过"))
    finally:
        fsm_state_var.reset(tok_s)
        fsm_ctx_var.reset(tok_c)
    return result, item


def test_step_done_double_mutation_seq_check_rejects_concurrent_write(monkeypatch, tmp_path):
    """[4-3] 写工具与 step_done 并发时旧验收不能错误放行——二次 mutation_seq 检查拦截。

    首次新鲜度检查通过后（fake fresh），并发写工具把 journal max_seq 推高
    （5→6，与登记时 mutation_seq 不一致）→ step_done 必须二次复查并拒绝，
    不得把基于旧验收的步骤标记完成。
    """
    calls = {"n": 0}

    def fake_check(verification, *, workspace="", mutation_seq=0, journal=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return True, "", []          # 首次检查通过（验收当时是新鲜的）
        return False, "journal_hit", ["x.py"]  # 二次复查发现新写入

    result, item = _step_done_run(
        monkeypatch, tmp_path,
        verif_mutation_seq=5,
        fake_check=fake_check,
        fake_max_seq=lambda self: 6,     # 并发写工具已把 journal 推高
    )
    assert calls["n"] == 2, "必须执行二次 mutation_seq 复查"
    assert not result.success
    assert "新写入" in result.message
    assert item["done"] is False, "旧验收不得被错误放行"
    assert item["verification"]["status"] == "stale"
    assert item["verification"]["invalidation_reason"] == "journal_hit"


def test_step_done_double_mutation_seq_check_allows_when_seq_unchanged(monkeypatch, tmp_path):
    """[4-3] 反向：无并发写（max_seq 与登记一致）时 step_done 正常放行。"""
    calls = {"n": 0}

    def fake_check(verification, *, workspace="", mutation_seq=0, journal=None):
        calls["n"] += 1
        return True, "", []

    result, item = _step_done_run(
        monkeypatch, tmp_path,
        verif_mutation_seq=5,
        fake_check=fake_check,
        fake_max_seq=lambda self: 5,     # 与登记时一致，无新写入
    )
    assert result.success
    assert calls["n"] == 1, "seq 未变化时无需二次复查"
    assert item["done"] is True


class _CommandLLM:
    """子会话 LLM：首次返回 command 工具调用（不跑真实命令），后续返回纯文本。"""

    def __init__(self):
        self.calls = 0

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("content", "")
            yield ("tool_calls", [{
                "id": "call_cmd", "type": "function",
                "function": {"name": "command",
                             "arguments": json.dumps({"command": "python --version"})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "任务结果摘要")
            yield ("usage", usage)


def test_command_timeout_s_passed_and_capped_by_remaining_budget(monkeypatch, tmp_path):
    """[4-4] command_timeout_s 实际传入 command 并受剩余执行预算封顶。

    ① command_timeout_cap_s=45、预算充足 → 模型收到的 command 调用 args.timeout=45；
    ② command_timeout_cap_s=1200、剩余预算仅 25s → args.timeout 被封顶到 < 25。
    """
    from backend.tools.base import ToolResult
    from backend.tools.subtask_tool import SubtaskTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))

    captured = {}

    async def fake_execute(self, **kwargs):
        captured.update(kwargs)
        return ToolResult(success=True, message="ok",
                          data={"output": "Python 3.13", "return_code": 0})

    monkeypatch.setattr("backend.tools.command_tools.CommandTool.execute", fake_execute)

    async def _run(cap_s, budget):
        _env(cfg=json.loads(json.dumps(_CFG)), llm=_CommandLLM())  # 每次独立 LLM（首轮必出 command）
        return await SubtaskTool()._stream_subtask(
            conv_id="conv-1", task_id="aabbccddeeff",
            system_prompt="你是一个子任务执行员", goal="执行命令",
            model="deepseek-v4-flash", api_key="sk-test",
            base_url="https://api.test/v1",
            api_format="chat_completions", reasoning_effort="none", max_tokens=100,
            allow_commands=["python --version"],
            command_timeout_cap_s=cap_s, budget_s=budget,
        )

    asyncio.run(_run(45, 600))
    assert captured.get("timeout") == 45, (
        f"command_timeout_s 必须实际传入 command，实际 {captured.get('timeout')}"
    )

    captured.clear()
    asyncio.run(_run(1200, 25))
    t = captured.get("timeout")
    assert t is not None and t < 25, f"剩余执行预算必须封顶 command timeout，实际 {t}"
    assert t >= 20, f"封顶值应贴近剩余预算而非过早衰减，实际 {t}"
