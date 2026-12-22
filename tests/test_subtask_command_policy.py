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

    tmp = tempfile.mkdtemp(prefix="dc_cmd_policy_")
    mm = MemoryManager(data_dir=tmp)
    ws = FakeWs()
    set_request_context(
        ws=ws, llm_manager=llm, memory=mm,
        config=json.loads(json.dumps(_CFG)),
        parent_conv_id="main", workspace=tmp,
    )
    return ws, tmp


def _policy_lists():
    from backend.tools.semantic_tasks import (
        _STATIC_CHECK_COMMANDS, _STATIC_FORBIDDEN_COMMANDS)
    return list(_STATIC_CHECK_COMMANDS), list(_STATIC_FORBIDDEN_COMMANDS)


def _stream_command(monkeypatch, command):
    from backend.tools.base import ToolResult
    from backend.tools.subtask_tool import SubtaskTool

    allow_commands, deny_commands = _policy_lists()
    probe = []

    async def _fake_exec(self, **kwargs):
        probe.append(kwargs)
        return ToolResult(success=True, message="ok",
                          data={"output": "ok", "return_code": 0})

    monkeypatch.setattr("backend.tools.command_tools.CommandTool.execute", _fake_exec)
    _env(CommandLLM(command))

    async def _run():
        return await SubtaskTool()._stream_subtask(
            conv_id="main", task_id="t1", system_prompt="你是执行者。", goal="执行命令",
            model="m", api_key="k", base_url="http://x",
            api_format="chat_completions", provider_id="deepseek",
            reasoning_effort="none", max_tokens=1024, tools=None,
            allow_commands=allow_commands, deny_commands=deny_commands,
            command_readonly_only=False,
        )

    result, usage, tool_events, reasoning, extension, end_reason = asyncio.run(_run())
    return probe, tool_events


DENIED_COMMANDS = [
    "cd sub && del x.txt",
    "del x.txt",
    "copy a b",
    "move a b",
    "powershell -NoProfile -Command x",
    "curl -o x http://a",
    "git -C repo checkout -- .",
    "git -C repo add .",
    "git --git-dir=.git stash drop",
    "pytest -q",
    "npm run build",
    "dotnet build",
]

ALLOWED_COMMANDS = [
    "git -C repo log -3",
    "git log --oneline -5",
    "cd sub && git status",
    "git branch -a",
    "git tag",
    "git config --get remote.origin.url",
    "dir D:\\服务系统",
    "type backend\\tools\\subtask_tool.py",
    "findstr tool_whitelist backend\\tools\\subtask_tool.py",
    "python -m ruff check backend",
]


@pytest.mark.parametrize("command", DENIED_COMMANDS)
def test_denied_commands_are_blocked(monkeypatch, command):
    probe, events = _stream_command(monkeypatch, command)
    assert probe == [], f"命中禁止前缀的命令不得执行：{command}"
    cmd_events = [e for e in events if e.get("name") == "command"]
    assert cmd_events, f"应有 command 工具事件：{command}"
    assert cmd_events[0]["success"] is False, f"command 事件应标记失败：{command}"
    assert cmd_events[0]["data"]["status"] == "denied_by_command_policy", (
        f"应命中命令策略拒绝：{command}，实得 {cmd_events[0]['data']}")


@pytest.mark.parametrize("command", ALLOWED_COMMANDS)
def test_readonly_commands_are_allowed(monkeypatch, command):
    probe, events = _stream_command(monkeypatch, command)
    assert len(probe) == 1, f"只读命令应被放行且只执行一次：{command}"
    assert probe[0].get("command") == command


def test_policy_lists_cover_readonly_and_forbidden():
    allow_commands, deny_commands = _policy_lists()
    assert "python -m ruff" in allow_commands
    assert "ruff" in allow_commands
    for name in ("del ", "copy ", "move ", "powershell", "curl ", "pytest", "npm", "dotnet"):
        assert name in deny_commands, f"禁止前缀表应包含：{name}"
    for name in ("git checkout", "git add", "git stash"):
        assert name in deny_commands, f"禁止前缀表应包含：{name}"
