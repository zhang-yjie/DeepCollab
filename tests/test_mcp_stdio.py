import asyncio
import json
import os
import shutil
import sys

import pytest

from backend.tools import mcp_stdio, tool_registry
from backend.tools.base import expose_tool_name
from backend.tools.mcp_bridge import UNTRUSTED_MARK, reset_mcp_tools


_FAKE_SERVER = r'''
import json
import os
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


sys.stderr.write("fake mcp server booting\n")
sys.stderr.flush()

TOOLS = [
    {"name": "echo", "description": "回显参数",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "env_probe", "description": "返回环境变量键名",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "cwd_probe", "description": "返回工作目录",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "argv_probe", "description": "返回进程参数",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "admin.tools.list", "description": "带点号的名称",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "boom", "description": "总是报错",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "silent", "description": "不回复",
     "inputSchema": {"type": "object", "properties": {}}},
]

if "--with-nonascii" in sys.argv:
    TOOLS.append({"name": "中文工具", "description": "非 ASCII 名称",
                  "inputSchema": {"type": "object", "properties": {}}})

while True:
    line = sys.stdin.readline()
    if not line:
        break
    line = line.strip()
    if not line:
        continue
    msg = json.loads(line)
    method = msg.get("method")
    mid = msg.get("id")
    if method == "initialize" and "--fail-init" in sys.argv:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32000, "message": "init denied"}})
        continue
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2025-06-18",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1.0"}}})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}})
    elif method == "tools/call":
        params = msg.get("params") or {}
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "silent":
            continue
        if name == "echo":
            data = {"isError": False, "content": [
                {"type": "text", "text": json.dumps(args, ensure_ascii=False)}]}
        elif name == "env_probe":
            data = {"isError": False, "content": [
                {"type": "text", "text": json.dumps(sorted(os.environ))}]}
        elif name == "cwd_probe":
            data = {"isError": False, "content": [
                {"type": "text", "text": os.getcwd()}]}
        elif name == "argv_probe":
            data = {"isError": False, "content": [
                {"type": "text", "text": json.dumps(sys.argv[1:], ensure_ascii=False)}]}
        elif name == "admin.tools.list":
            data = {"isError": False, "content": [
                {"type": "text", "text": "dot-ok"}]}
        else:
            data = {"isError": True, "content": [
                {"type": "text", "text": "boom"}]}
        send({"jsonrpc": "2.0", "id": mid, "result": data})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32601, "message": "unknown method"}})
'''


@pytest.fixture(autouse=True)
def _isolated_mcp_stdio():
    reset_mcp_tools()
    mcp_stdio.reset_approvals()
    yield
    for client in list(mcp_stdio._clients.values()):
        proc = client.proc
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
    mcp_stdio._clients.clear()
    reset_mcp_tools()
    mcp_stdio.reset_approvals()


def _yes(spec):
    return True


def _no(spec):
    return False


def _runtime_ok() -> str:
    stem = os.path.splitext(os.path.basename(sys.executable))[0].lower()
    if stem not in mcp_stdio.ALLOWED_EXECUTABLES:
        pytest.skip(f"当前解释器 {stem} 不在白名单，无法做端到端用例")
    return sys.executable


def _write_server(tmp_path) -> str:
    script = tmp_path / "fake_server.py"
    script.write_text(_FAKE_SERVER, encoding="utf-8")
    return str(script)


def _spec(script: str, **over) -> dict:
    spec = {
        "id": "fake",
        "executable": sys.executable,
        "args": [script, "--tag", "plain"],
        "env": {"PYTHONIOENCODING": "utf-8"},
        "call_timeout_s": 20,
    }
    spec.update(over)
    return spec


def _alias(server: str, tool: str) -> str:
    return f"mcp__{server}__{tool}"


def test_denied_interpreter_rejected():
    checked = 0
    for name in ("cmd", "powershell", "bash", "sh"):
        if not shutil.which(name):
            continue
        with pytest.raises(ValueError):
            mcp_stdio.resolve_executable(name)
        checked += 1
    if not checked:
        pytest.skip("环境里没有可用于测试的解释器")


def test_non_whitelisted_runtime_rejected():
    for name in ("where", "curl", "tar", "findstr", "whoami"):
        path = shutil.which(name)
        if not path:
            continue
        stem = os.path.splitext(os.path.basename(path))[0].lower()
        if stem in mcp_stdio.DENIED_EXECUTABLES or stem in mcp_stdio.ALLOWED_EXECUTABLES:
            continue
        with pytest.raises(ValueError):
            mcp_stdio.resolve_executable(name)
        return
    pytest.skip("找不到可用于测试的非白名单可执行文件")


def test_executable_with_shell_meta_rejected():
    for raw in ("npx && calc", "npx | calc", "npx > out.txt", "$(whoami)",
                "npx; calc", "npx `id`", "npx\ncalc"):
        with pytest.raises(ValueError):
            mcp_stdio.resolve_executable(raw)


def test_empty_executable_rejected():
    with pytest.raises(ValueError):
        mcp_stdio.resolve_executable("   ")


def test_args_must_be_string_array():
    with pytest.raises(ValueError):
        mcp_stdio.check_args("npx -y some-package")
    with pytest.raises(ValueError):
        mcp_stdio.check_args(["ok", 123])
    with pytest.raises(ValueError):
        mcp_stdio.check_args(["a\nb"])
    assert mcp_stdio.check_args(None) == []
    assert mcp_stdio.check_args(["-y", "pkg"]) == ["-y", "pkg"]


def test_env_sensitive_keys_not_inherited(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-leak-value")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", "C:/secret/data")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    env = mcp_stdio.build_env()
    assert "DEEPSEEK_API_KEY" not in env
    assert "SUPERGUY_DATA_DIR" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "sk-leak-value" not in env.values()
    assert "aws-secret" not in env.values()


def test_env_explicit_keys_allowed(monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-leak-value")
    env = mcp_stdio.build_env({"GITHUB_TOKEN": "t-1", "CUSTOM_FLAG": "1"})
    assert env["GITHUB_TOKEN"] == "t-1"
    assert env["CUSTOM_FLAG"] == "1"
    assert "DEEPSEEK_API_KEY" not in env


def test_env_invalid_name_rejected():
    with pytest.raises(ValueError):
        mcp_stdio.build_env({"BAD-NAME": "1"})
    with pytest.raises(ValueError):
        mcp_stdio.build_env({"OK_NAME": ["a"]})


def test_validate_spec_rejects_bad_id():
    for bad in ("", "../x", "a b", "x" * 65, "a/b"):
        with pytest.raises(ValueError):
            mcp_stdio.validate_spec(
                {"id": bad, "executable": sys.executable, "args": []})


def test_validate_spec_rejects_unknown_transport():
    for bad in ("sse", "websocket", "tcp"):
        with pytest.raises(ValueError):
            mcp_stdio.validate_spec(
                {"id": "x", "transport": bad, "executable": sys.executable, "args": []})


def test_validate_spec_normalizes():
    spec = mcp_stdio.validate_spec({
        "id": "srv", "executable": sys.executable, "args": ["-y", "p"],
        "call_timeout_s": 9999,
    })
    assert spec["id"] == "srv"
    assert spec["transport"] == "stdio"
    assert spec["args"] == ["-y", "p"]
    assert spec["call_timeout_s"] == mcp_stdio.CALL_TIMEOUT_S
    assert os.path.isabs(spec["executable"])


def test_fingerprint_tracks_args_and_env_keys_not_values():
    base = {"id": "s", "executable": "/x/npx", "args": ["-y", "a"],
            "env": {"TOKEN": "v1"}}
    mark = mcp_stdio.fingerprint(base)
    assert mark == mcp_stdio.fingerprint({**base, "env": {"TOKEN": "v2"}})
    assert mark != mcp_stdio.fingerprint({**base, "args": ["-y", "b"]})
    assert mark != mcp_stdio.fingerprint(
        {**base, "env": {"TOKEN": "v1", "OTHER": "1"}})


def test_server_cwd_is_isolated(tmp_path):
    cwd = mcp_stdio.server_cwd(str(tmp_path), "fake")
    assert os.path.isdir(cwd)
    assert os.path.abspath(cwd) == os.path.abspath(str(tmp_path / "mcp" / "fake"))


def test_describe_spec_shows_env_keys_not_values():
    text = mcp_stdio.describe_spec({
        "id": "s", "executable": "/x/npx", "args": ["-y"],
        "env": {"GITHUB_TOKEN": "secret-value"},
    })
    assert "GITHUB_TOKEN" in text
    assert "secret-value" not in text


def test_connect_registers_tools_and_calls(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        info = await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        assert info["status"] == "connected"
        assert _alias("fake", "echo") in info["tools"]
        assert mcp_stdio.get_client("fake").ready is True
        tool = tool_registry.get(_alias("fake", "echo"))
        assert tool is not None
        assert tool_registry.get(expose_tool_name(_alias("fake", "echo"))) is tool
        result = await tool.execute(text="hi")
        assert result.success is True
        assert result.data["trust"] == "untrusted"
        assert result.message == UNTRUSTED_MARK
        payload = json.loads(result.data["result"]["content"][0]["text"])
        assert payload == {"text": "hi"}
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_internal_kwargs_not_forwarded_to_server(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "echo"))
        result = await tool.execute(
            text="hi", __conv_id__="c1", __workspace__="w",
            __config__={"k": "v"}, __memory__=None, __tool_call_id__="t1")
        payload = json.loads(result.data["result"]["content"][0]["text"])
        assert payload == {"text": "hi"}
        assert not any(str(k).startswith("__") for k in payload)
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_shell_meta_in_args_passed_literally(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)
    marker = "x; rm -rf / && echo pwned"

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script, args=[script, "--tag", marker]),
            data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "argv_probe"))
        result = await tool.execute()
        argv = json.loads(result.data["result"]["content"][0]["text"])
        assert argv == ["--tag", marker]
        assert not (tmp_path / "pwned").exists()
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_subprocess_env_has_no_credentials(tmp_path, monkeypatch):
    _runtime_ok()
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-leak-value")
    monkeypatch.setenv("SUPERGUY_DATA_DIR", "C:/secret/data")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws-secret")
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "env_probe"))
        result = await tool.execute()
        names = json.loads(result.data["result"]["content"][0]["text"])
        assert "DEEPSEEK_API_KEY" not in names
        assert "SUPERGUY_DATA_DIR" not in names
        assert "AWS_SECRET_ACCESS_KEY" not in names
        assert "PYTHONIOENCODING" in names
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_subprocess_cwd_isolated_from_workspace(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "cwd_probe"))
        result = await tool.execute()
        cwd = result.data["result"]["content"][0]["text"]
        assert os.path.abspath(cwd) == os.path.abspath(str(tmp_path / "mcp" / "fake"))
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_dotted_remote_name_registered_and_callable(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "admin_tools_list"))
        assert tool is not None
        assert tool.remote_name == "admin.tools.list"
        result = await tool.execute()
        assert result.data["result"]["content"][0]["text"] == "dot-ok"
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_server_error_marked_as_failure(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "boom"))
        result = await tool.execute()
        assert result.success is False
        assert result.data["status"] == "error"
        assert "boom" in result.message
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_request_timeout_raises(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script, call_timeout_s=1), data_dir=str(tmp_path), confirm=_yes)
        tool = tool_registry.get(_alias("fake", "silent"))
        result = await tool.execute()
        assert result.success is False
        assert "超时" in result.message
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_stderr_captured(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        client = mcp_stdio.get_client("fake")
        for _ in range(100):
            if client.stderr_tail:
                break
            await asyncio.sleep(0.02)
        assert any("booting" in line for line in client.stderr_tail)
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_disconnect_unregisters_and_exits(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        client = mcp_stdio.get_client("fake")
        proc = client.proc
        assert tool_registry.get(_alias("fake", "echo")) is not None
        assert await mcp_stdio.disconnect_server("fake") is True
        assert tool_registry.get(_alias("fake", "echo")) is None
        assert mcp_stdio.get_client("fake") is None
        assert proc.returncode is not None

    asyncio.run(_go())


def test_confirm_denied_blocks_spawn(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        with pytest.raises(PermissionError):
            await mcp_stdio.connect_server(
                _spec(script), data_dir=str(tmp_path), confirm=_no)
        assert mcp_stdio.get_client("fake") is None
        assert tool_registry.get(_alias("fake", "echo")) is None

    asyncio.run(_go())


def test_confirm_once_then_skipped(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)
    calls = []

    def _counting(spec):
        calls.append(spec["id"])
        return True

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_counting)
        await mcp_stdio.disconnect_server("fake")
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_counting)
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())
    assert calls == ["fake"]


def test_changed_spec_requires_new_confirm(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        await mcp_stdio.disconnect_server("fake")
        with pytest.raises(PermissionError):
            await mcp_stdio.connect_server(
                _spec(script, args=[script, "--tag", "changed"]),
                data_dir=str(tmp_path), confirm=_no)

    asyncio.run(_go())


def test_missing_executable_rejected_before_spawn(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        with pytest.raises(ValueError):
            await mcp_stdio.connect_server(
                _spec(script, executable=str(tmp_path / "nope.exe")),
                data_dir=str(tmp_path), confirm=_yes)
        assert mcp_stdio.get_client("fake") is None

    asyncio.run(_go())


def test_close_all_closes_every_client(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        assert await mcp_stdio.close_all() == 1
        assert mcp_stdio.get_client("fake") is None
        assert tool_registry.get(_alias("fake", "echo")) is None

    asyncio.run(_go())


def test_connect_from_config_skips_disabled(tmp_path):
    async def _go():
        results = await mcp_stdio.connect_from_config(
            {"mcp_servers": [
                {"id": "off", "enabled": False, "executable": sys.executable},
                {"id": "draft"},
            ]},
            data_dir=str(tmp_path), confirm=_yes)
        assert results == []

    asyncio.run(_go())


def test_connect_from_config_reports_error(tmp_path):
    async def _go():
        results = await mcp_stdio.connect_from_config(
            {"mcp_servers": [
                {"id": "bad", "enabled": True, "executable": "no-such-runtime-xyz"},
            ]},
            data_dir=str(tmp_path), confirm=_yes)
        assert results[0]["server"] == "bad"
        assert results[0]["status"] == "error"

    asyncio.run(_go())


def test_invalid_remote_tool_skipped_not_blocking(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        info = await mcp_stdio.connect_server(
            _spec(script, args=[script, "--with-nonascii"]),
            data_dir=str(tmp_path), confirm=_yes)
        assert info["status"] == "connected"
        assert _alias("fake", "echo") in info["tools"]
        assert [item["tool"] for item in info["skipped"]] == ["中文工具"]
        assert tool_registry.get(_alias("fake", "echo")) is not None
        await mcp_stdio.disconnect_server("fake")

    asyncio.run(_go())


def test_handshake_failure_leaves_no_residue(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        with pytest.raises(RuntimeError):
            await mcp_stdio.connect_server(
                _spec(script, args=[script, "--fail-init"]),
                data_dir=str(tmp_path), confirm=_yes)
        assert mcp_stdio.get_client("fake") is None
        assert tool_registry.get(_alias("fake", "echo")) is None

    asyncio.run(_go())


def test_reconnect_reuses_live_client(tmp_path):
    _runtime_ok()
    script = _write_server(tmp_path)

    async def _go():
        first = await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        assert first["status"] == "connected"
        client = mcp_stdio.get_client("fake")
        proc = client.proc
        assert client.ready is True
        second = await mcp_stdio.connect_server(
            _spec(script), data_dir=str(tmp_path), confirm=_yes)
        assert second["status"] == "already_connected"
        assert second["tools"] == first["tools"]
        assert mcp_stdio.get_client("fake") is client
        assert client.proc is proc
        assert proc.returncode is None
        assert await mcp_stdio.disconnect_server("fake") is True
        assert proc.returncode is not None

    asyncio.run(_go())


def test_cancelled_connect_leaves_no_residue(tmp_path, monkeypatch):
    _runtime_ok()
    script = _write_server(tmp_path)
    seen = {}

    async def _cancelled(self):
        seen["client"] = self
        seen["proc"] = self.proc
        raise asyncio.CancelledError()

    monkeypatch.setattr(
        mcp_stdio.McpStdioClient, "initialize", _cancelled)

    async def _go():
        with pytest.raises(asyncio.CancelledError):
            await mcp_stdio.connect_server(
                _spec(script), data_dir=str(tmp_path), confirm=_yes)

    asyncio.run(_go())
    client = seen["client"]
    assert client.ready is False
    assert client.proc is None
    assert seen["proc"].returncode is not None
    assert mcp_stdio.get_client("fake") is None
    assert tool_registry.get(_alias("fake", "echo")) is None
    assert tool_registry.get(expose_tool_name(_alias("fake", "echo"))) is None

