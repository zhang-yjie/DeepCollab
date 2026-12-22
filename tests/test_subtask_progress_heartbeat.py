import asyncio
import json
import os
import sys
import tempfile
import time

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
    def __init__(self, hook=None):
        self.sent = []
        self.hook = hook

    async def send_json(self, payload):
        self.sent.append(payload)
        if self.hook:
            self.hook(payload)


class FakeLLM:
    def __init__(self, final_status="completed", delay=0.0):
        self.calls = 0
        self.final_status = final_status
        self.delay = delay

    async def stream_chat_with_tools(self, messages, tools, model, api_key, base_url,
                                     api_format="chat_completions", cancel_event=None, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
        if self.calls == 1:
            yield ("tool_calls", [{
                "id": "call_1", "type": "function",
                "function": {"name": "file_read", "arguments": "{\"path\": \"not_exist.txt\"}"},
            }])
            yield ("usage", usage)
        else:
            yield ("text", '{"status": "completed", "result": "完工结论"}')
            yield ("usage", usage)


def _env(llm=None, hook=None):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_hb_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs(hook=hook)
    set_request_context(
        ws=ws, llm_manager=llm or FakeLLM(),
        memory=mm, config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws


def test_tool_arg_summary_picks_known_keys():
    from backend.tools.subtask_tool import _tool_arg_summary

    assert _tool_arg_summary("command", {"command": "pytest -q", "timeout": 30}) == "command=pytest -q"
    assert _tool_arg_summary(
        "file_read", {"path": "a.py", "start_line": 1, "end_line": 20}
    ) == "path=a.py start_line=1 end_line=20"
    assert _tool_arg_summary("command", {}) == ""
    assert _tool_arg_summary("command", None) == ""


def test_tool_arg_summary_single_line_and_truncated():
    from backend.tools.subtask_tool import _tool_arg_summary

    patched = _tool_arg_summary("apply_patch", {"patch": "*** Begin Patch\n*** End Patch"})
    assert patched == "patch=*** Begin Patch *** End Patch"
    long_text = _tool_arg_summary("command", {"command": "x" * 400})
    assert len(long_text) == 160
    assert long_text.endswith("…")
    assert "\n" not in long_text
    multi = _tool_arg_summary("explore", {"goal": "找调用链", "scope": ["backend", "src"]})
    assert multi == "goal=找调用链 scope=backend, src"


def test_heartbeat_runner_reports_current_tool():
    from backend.tools.subtask_tool import SubtaskTool

    ws = FakeWs()
    hb = {
        "iter": 3, "last_tool": "grep", "last_tool_status": "done", "seq": 0,
        "current_tool": "command", "current_args": "command=pytest -q",
        "current_started_at": time.time() - 5,
    }
    fin = asyncio.Event()

    async def run():
        task = asyncio.create_task(SubtaskTool()._heartbeat_runner(
            ws, "t1", "c1", hb, fin, 0.5, 900, time.monotonic()))
        await asyncio.sleep(1.3)
        fin.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    events = [p for p in ws.sent if p.get("type") == "subtask_progress"]
    assert events
    ev = events[0]
    assert ev["current_tool"] == "command"
    assert ev["current_args"] == "command=pytest -q"
    assert 4.0 <= ev["current_elapsed_s"] <= 60.0
    assert ev["execution_timeout_s"] == 900
    assert ev["iteration"] == 3
    assert ev["last_tool"] == "grep"
    assert ev["event_seq"] >= 1


def test_heartbeat_runner_reports_no_current_tool_when_idle():
    from backend.tools.subtask_tool import SubtaskTool

    ws = FakeWs()
    hb = {"iter": 1, "last_tool": "file_read", "last_tool_status": "done", "seq": 0,
          "current_tool": "", "current_args": "", "current_started_at": 0.0}
    fin = asyncio.Event()

    async def run():
        task = asyncio.create_task(SubtaskTool()._heartbeat_runner(
            ws, "t2", "c2", hb, fin, 0.5, 600, time.monotonic()))
        await asyncio.sleep(1.3)
        fin.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(run())
    events = [p for p in ws.sent if p.get("type") == "subtask_progress"]
    assert events
    assert events[0]["current_tool"] == ""
    assert events[0]["current_args"] == ""
    assert events[0]["current_elapsed_s"] == 0.0


def test_hb_state_tracks_tool_lifecycle(monkeypatch):
    from backend.tools.subtask_tool import SubtaskTool

    captured = {}

    async def fake_runner(self, ws, task_id, conv_id, hb_state, hb_finished,
                          interval_s, execution_timeout_s, t0, parent_conv_id=""):
        captured["hb"] = hb_state
        await hb_finished.wait()

    monkeypatch.setattr(SubtaskTool, "_heartbeat_runner", fake_runner)
    snapshots = []

    def hook(payload):
        hb = captured.get("hb")
        if hb is not None and payload.get("type") == "subtask_tool_event":
            snapshots.append((payload.get("status"), dict(hb)))

    ws = _env(llm=FakeLLM(delay=0.05), hook=hook)
    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))
    assert r.success
    running = [snap for status, snap in snapshots if status == "running"]
    finished = [snap for status, snap in snapshots if status in ("done", "error")]
    assert running and finished
    assert running[0]["current_tool"] == "file_read"
    assert running[0]["current_args"] == "path=not_exist.txt"
    assert running[0]["current_started_at"] > 0
    assert finished[0]["current_tool"] == ""
    assert finished[0]["current_args"] == ""
    assert finished[0]["current_started_at"] == 0.0
    assert finished[0]["last_tool"] == "file_read"


def test_tool_event_carries_arguments_summary():
    ws = _env()
    from backend.tools.subtask_tool import SubtaskTool

    r = asyncio.run(SubtaskTool().execute(role="subtask", goal="执行任务"))
    assert r.success
    running = [p for p in ws.sent
               if p.get("type") == "subtask_tool_event" and p.get("status") == "running"]
    assert running
    assert running[0]["arguments_summary"] == "path=not_exist.txt"
