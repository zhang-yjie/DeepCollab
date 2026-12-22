import asyncio
import inspect
import json
import os
import sys
import tempfile

_BACKEND = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BACKEND not in sys.path:
    sys.path.insert(0, _BACKEND)

_CFG = {
    "permission_mode": "yolo",
    "roles": {
        "main": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
        "worker": {"provider_id": "deepseek", "model": "deepseek-v4-flash"},
    },
    "providers": [{
        "id": "deepseek", "api_key": "sk-test",
        "base_url": "https://api.deepseek.com/v1", "api_format": "chat_completions",
    }],
    "guards": {"subtask_timeout_s": 300},
}


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send_json(self, payload):
        self.sent.append(payload)


class CommandLLM:
    def __init__(self, command):
        self.command = command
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
                             "arguments": json.dumps({"command": self.command})},
            }])
            yield ("usage", usage)
        else:
            yield ("text", "任务结果摘要")
            yield ("usage", usage)


def _env(llm):
    from backend.core.context import set_request_context
    from backend.memory.store import MemoryManager

    tmp = tempfile.mkdtemp(prefix="dc_static_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm, memory=mm,
        config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws, tmp


def _stream_command(monkeypatch, command, *, allow_commands=None, deny_commands=None,
                    command_readonly_only=False):
    from backend.tools.base import ToolResult
    from backend.tools.subtask_tool import SubtaskTool

    probe = []

    async def _fake_exec(self, **kwargs):
        probe.append(kwargs)
        return ToolResult(success=True, message="ok", data={"output": "ok", "return_code": 0})

    monkeypatch.setattr("backend.tools.command_tools.CommandTool.execute", _fake_exec)
    _env(CommandLLM(command))

    async def _run():
        return await SubtaskTool()._stream_subtask(
            conv_id="main", task_id="t1", system_prompt="你是执行者。", goal="执行命令",
            model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="none", max_tokens=1024, tools=None,
            allow_commands=allow_commands, deny_commands=deny_commands,
            command_readonly_only=command_readonly_only,
        )

    result, usage, tool_events, reasoning, extension, end_reason = asyncio.run(_run())
    return probe, tool_events


class _Mem:
    def __init__(self, tags):
        self._tags = list(tags or [])

    def get_expertise(self, conv_id):
        return list(self._tags)


class _Fctx:
    def __init__(self, tags):
        self.memory = _Mem(tags)
        self.conv_id = "c1"
        self.websocket = None


def _envelope(ids, status="completed"):
    return json.dumps({
        "status": status, "summary": "ok",
        "cases": [
            {"id": str(i), "description": f"d{i}", "passed": True, "evidence": "静态核对证据"}
            for i in ids
        ],
        "changed_files": [], "evidence": [], "errors": [],
    })


def _capture(captured, envelope_json):
    from backend.tools.base import ToolResult

    async def _fake(self, **kwargs):
        captured.update(kwargs)
        return ToolResult(success=True, message="ok",
                          data={"result": envelope_json, "task_id": "t1", "ref": "t1"})

    return _fake


def test_deny_prefix_blocks_command_execution(monkeypatch):
    probe, events = _stream_command(
        monkeypatch, "pytest -q",
        allow_commands=["ruff"], deny_commands=["pytest"],
    )
    assert probe == [], "命中禁止前缀的命令不得执行（yolo 与白名单不得豁免）"
    cmd_events = [e for e in events if e.get("name") == "command"]
    assert cmd_events and cmd_events[0]["success"] is False
    assert cmd_events[0]["data"]["status"] == "denied_by_command_policy"
    assert cmd_events[0]["data"]["denied_prefix"] == "pytest"


def test_allowlist_longest_match_beats_deny(monkeypatch):
    probe, events = _stream_command(
        monkeypatch, "python -m ruff check .",
        allow_commands=["python -m ruff check"], deny_commands=["python"],
    )
    assert len(probe) == 1, "白名单长前缀命中优先于禁止短前缀（lint 命令应放行）"
    assert probe[0].get("command") == "python -m ruff check ."


def test_deny_does_not_block_readonly_command(monkeypatch):
    probe, events = _stream_command(
        monkeypatch, "git diff HEAD",
        allow_commands=["ruff"], deny_commands=["node", "pytest"],
        command_readonly_only=True,
    )
    assert len(probe) == 1, "未命中禁止前缀的只读命令应正常放行"


def test_subtask_execute_accepts_and_forwards_deny_commands():
    from backend.tools.subtask_tool import SubtaskTool

    assert "deny_commands" in inspect.signature(SubtaskTool.execute).parameters
    assert "deny_commands" in inspect.signature(SubtaskTool._stream_subtask).parameters
    assert "deny_commands=deny_commands" in inspect.getsource(SubtaskTool.execute)


def test_static_mode_child_session_constraints(monkeypatch):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import (
        EXPLORE_TOOL_WHITELIST, _STATIC_CHECK_COMMANDS, _STATIC_FORBIDDEN_COMMANDS,
        DebugTestTool,
    )

    captured = {}
    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                        _capture(captured, _envelope([1])))
    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "核对 X"}], scope=["backend/tools"],
            method=["读码核对"], check_mode="static", step_id=7,
        ))
    finally:
        fsm_ctx_var.reset(tok)
    assert captured["tool_whitelist"] == list(EXPLORE_TOOL_WHITELIST)
    assert "apply_patch" not in captured["tool_whitelist"], "静态核对不应开放写工具"
    assert captured["command_readonly_only"] is False, "静态核对的命令限制由禁止前缀表承担，不再收紧只读白名单"
    for name in ("del ", "copy ", "move ", "powershell", "git checkout", "git add"):
        assert name in captured["deny_commands"], f"写文件/破坏类命令应被拒绝：{name}"
    assert captured["write_scope"] == [], "静态核对应显式传空写范围"
    assert captured["allow_commands"] == list(_STATIC_CHECK_COMMANDS)
    assert captured["deny_commands"] == list(_STATIC_FORBIDDEN_COMMANDS)
    for name in ("ruff", "mypy", "flake8"):
        assert name in captured["allow_commands"]
    for name in ("pytest", "npm", "go", "cargo", "make", "dotnet"):
        assert name in captured["deny_commands"]
    assert "tsc --noemit" in captured["allow_commands"]
    assert "tsc -p" not in captured["allow_commands"], "不带 --noEmit 的类型检查可能写出产物"
    assert "tsc" in captured["deny_commands"]
    for name in ("eslint --fix", "ruff --fix", "ruff format", "black", "prettier", "gofmt"):
        assert name in captured["deny_commands"], f"会改写文件的检查命令应被拒绝：{name}"


def test_static_mode_goal_text_differs_from_test_mode(monkeypatch):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                        _capture({}, _envelope([1])))
    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        static_cap = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(static_cap, _envelope([1])))
        asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "核对 X"}], scope=["a.py"],
            method=["读码核对"], check_mode="static",
        ))
        test_cap = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(test_cap, _envelope([1])))
        asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "用例 X"}], scope=["a.py"],
            method=["跑测试"],
        ))
    finally:
        fsm_ctx_var.reset(tok)
    assert "只读静态核对任务" in static_cap["goal"]
    assert "不得修改" in static_cap["goal"]
    assert "pytest" in static_cap["goal"]
    assert "核对范围" in static_cap["goal"]
    assert "自测调试任务" in test_cap["goal"]
    assert "核对范围" not in test_cap["goal"]


def test_invalid_check_mode_rejected_and_default_is_test(monkeypatch):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import _DEBUG_TEST_COMMANDS, DebugTestTool

    called = {"v": False}

    async def _fake(self, **kwargs):
        called["v"] = True
        from backend.tools.base import ToolResult
        return ToolResult(success=True, message="ok", data={"result": _envelope([1])})

    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute", _fake)
    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        bad = asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "x"}], scope=["a.py"],
            method=["m"], check_mode="review",
        ))
        assert not bad.success and "check_mode" in bad.message
        assert called["v"] is False, "非法 check_mode 不应触发子会话"
        default = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(default, _envelope([1])))
        ok = asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "x"}], scope=["a.py"], method=["m"],
        ))
    finally:
        fsm_ctx_var.reset(tok)
    assert ok.success and ok.data["check_mode"] == "test"
    assert default["allow_commands"] == list(_DEBUG_TEST_COMMANDS)
    assert default["deny_commands"] is None
    assert default["tool_whitelist"] is None
    assert default["command_readonly_only"] is False
    assert default["write_scope"] == ["a.py"]


def test_static_mode_registers_pending_verification(monkeypatch, tmp_path):
    from types import SimpleNamespace

    from backend.core.context import fsm_ctx_var, fsm_state_var
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    item = {"id": 3, "step": "实现 X", "tests": ["核对 X"], "done": False}
    state = SimpleNamespace(conv_id="c1", plan_list=[item], mode="build")
    monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                        _capture({}, _envelope([1])))
    tok_s = fsm_state_var.set(state)
    tok_c = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        r = asyncio.run(DebugTestTool().execute(
            cases=[{"id": "1", "description": "核对 X"}], scope=[str(tmp_path)],
            method=["读码核对"], check_mode="static", step_id=3,
        ))
    finally:
        fsm_state_var.reset(tok_s)
        fsm_ctx_var.reset(tok_c)
    assert r.success, r.message
    assert r.data["pending_verification"] is True
    assert r.data["check_mode"] == "static"
    assert "静态核对记录" in r.message
    assert item["verification"]["status"] == "pending"
    assert item["verification"]["verified"] is False
    assert item["verification"]["files"] == {}
    assert item["verification"]["watch_roots"] == [str(tmp_path)]


def test_resume_inherits_check_mode_from_state(monkeypatch, tmp_path):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import _DEBUG_TEST_COMMANDS, DebugTestTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = tmp_path / "subtasks"
    d.mkdir(parents=True, exist_ok=True)
    tid = "aabbccddeeff"
    (d / f"{tid}.state.json").write_text(json.dumps({
        "schema_version": 2, "messages": [], "status": "failed", "resumable": True,
        "resume_count": 1,
        "original_request": {
            "tool_name": "debug_test", "scope": ["a.py"], "check_mode": "static",
        },
    }), encoding="utf-8")

    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        captured = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(captured, _envelope([1])))
        r = asyncio.run(DebugTestTool().execute(
            resume={"conv_id": "cv1", "task_id": tid}))
        assert r.success, r.message
        assert r.data["check_mode"] == "static"
        assert captured["command_readonly_only"] is False
        assert captured["write_scope"] == []
        assert "apply_patch" not in (captured["tool_whitelist"] or [])

        legacy = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(legacy, _envelope([1])))
        r2 = asyncio.run(DebugTestTool().execute(
            resume={"conv_id": "cv1", "task_id": "ffffffffffff"}))
    finally:
        fsm_ctx_var.reset(tok)
    assert r2.success, r2.message
    assert r2.data["check_mode"] == "test", "旧检查点无 check_mode 字段应回落 test"
    assert legacy["command_readonly_only"] is False
    assert legacy["allow_commands"] == list(_DEBUG_TEST_COMMANDS)


def test_resume_explicit_check_mode_wins(monkeypatch, tmp_path):
    from backend.core.context import fsm_ctx_var
    from backend.tools.semantic_tasks import DebugTestTool

    monkeypatch.setattr("backend.config.get_data_dir", lambda: str(tmp_path))
    d = tmp_path / "subtasks"
    d.mkdir(parents=True, exist_ok=True)
    tid = "aabbccddeeff"
    (d / f"{tid}.state.json").write_text(json.dumps({
        "schema_version": 2, "messages": [], "status": "failed", "resumable": True,
        "resume_count": 1,
        "original_request": {"tool_name": "debug_test", "scope": ["a.py"], "check_mode": "test"},
    }), encoding="utf-8")

    tok = fsm_ctx_var.set(_Fctx(["programming"]))
    try:
        captured = {}
        monkeypatch.setattr("backend.tools.subtask_tool.SubtaskTool.execute",
                            _capture(captured, _envelope([1])))
        r = asyncio.run(DebugTestTool().execute(
            resume={"conv_id": "cv1", "task_id": tid}, check_mode="static"))
    finally:
        fsm_ctx_var.reset(tok)
    assert r.data["check_mode"] == "static", "显式传入的 check_mode 优先于检查点记录"
    assert captured["command_readonly_only"] is False


def test_contract_guide_documents_static_mode():
    from backend.core.prompt_registry import get_guide_content

    content = get_guide_content("contract-debug-test")
    assert content, "契约 guide 应可加载"
    assert "check_mode=static" in content
    assert "静态证据" in content


def test_plan_tests_field_mentions_static_mode():
    from backend.tools.plan_tools import PlanTool

    desc = PlanTool.parameters["properties"]["steps"]["items"]["properties"]["tests"]["description"]
    assert "check_mode=static" in desc
    assert "只读" in desc or "静态核对" in desc


def test_debug_test_description_mentions_check_mode():
    from backend.tools.semantic_tasks import DebugTestTool

    assert "check_mode=static" in DebugTestTool.description
    assert "只报告不修复" in DebugTestTool.description
