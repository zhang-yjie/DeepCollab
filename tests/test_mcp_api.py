import json
import os
import sys
import time

import pytest

from conftest import api_headers

from backend.tools import mcp_stdio, tool_registry
from backend.tools.mcp_bridge import reset_mcp_tools


_FAKE_SERVER = r'''
import json
import os
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


sys.stderr.write("fake mcp api server booting\n")
sys.stderr.flush()

TOOLS = [
    {"name": "echo", "description": "回显参数",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}},
    {"name": "env_probe", "description": "返回环境变量键名",
     "inputSchema": {"type": "object", "properties": {}}},
]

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
        if name == "echo":
            data = {"isError": False, "content": [
                {"type": "text", "text": json.dumps(args, ensure_ascii=False)}]}
        elif name == "env_probe":
            data = {"isError": False, "content": [
                {"type": "text", "text": json.dumps(sorted(os.environ))}]}
        else:
            data = {"isError": True, "content": [{"type": "text", "text": "boom"}]}
        send({"jsonrpc": "2.0", "id": mid, "result": data})
    elif mid is not None:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32601, "message": "unknown method"}})
'''


@pytest.fixture(autouse=True)
def _isolated_mcp():
    reset_mcp_tools()
    mcp_stdio.reset_approvals()
    mcp_stdio._last_errors.clear()
    yield
    for client in list(mcp_stdio._clients.values()):
        proc = client.proc
        if proc is not None and proc.returncode is None:
            try:
                proc.kill()
            except Exception:
                pass
    mcp_stdio._clients.clear()
    mcp_stdio._last_errors.clear()
    reset_mcp_tools()
    mcp_stdio.reset_approvals()


def _write_server(tmp_path) -> str:
    script = tmp_path / "fake_api_server.py"
    script.write_text(_FAKE_SERVER, encoding="utf-8")
    return str(script)


def _spec(script: str, **over) -> dict:
    spec = {
        "id": "fake",
        "executable": sys.executable,
        "args": [script],
        "env": {"PYTHONIOENCODING": "utf-8"},
        "call_timeout_s": 20,
        "enabled": True,
    }
    spec.update(over)
    return spec


def _client(tmp_path, monkeypatch):
    monkeypatch.setenv("SUPERGUY_DATA_DIR", str(tmp_path))
    from fastapi.testclient import TestClient

    import backend.main as main_mod

    return TestClient(main_mod.app, headers=api_headers())


def _status_of(client, server_id: str) -> dict:
    for item in client.get("/api/mcp/servers").json()["servers"]:
        if item["server"] == server_id:
            return item
    raise AssertionError(f"状态列表里没有 {server_id}")


def test_status_empty(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        assert client.get("/api/mcp/servers").json() == {"servers": []}


def test_put_saves_and_hides_env_values(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    spec = _spec(script, env={"GITHUB_TOKEN": "ghp-secret-value"})
    with _client(tmp_path, monkeypatch) as client:
        r = client.put("/api/mcp/servers", json={"servers": [spec]})
        assert r.json()["ok"] is True, r.text
        assert "ghp-secret-value" not in r.text
        detail = _status_of(client, "fake")
        assert detail["env_keys"] == ["GITHUB_TOKEN"]
        assert detail["enabled"] is True
        assert detail["connected"] is False
        raw = client.get("/api/mcp/servers").text
        assert "GITHUB_TOKEN" in raw
        assert "ghp-secret-value" not in raw


def test_put_rejects_shell_meta_executable(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    spec = _spec(script, executable="npx && calc")
    with _client(tmp_path, monkeypatch) as client:
        r = client.put("/api/mcp/servers", json={"servers": [spec]})
        assert r.json()["ok"] is False
        assert "shell 元字符" in r.json()["error"]
        assert client.get("/api/mcp/servers").json()["servers"] == []


def test_connect_requires_confirmation(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        body = client.post("/api/mcp/servers/fake/connect").json()
        assert body["ok"] is False
        assert body["status"] == "confirm_required"
        assert sys.executable in body["detail"]
        assert mcp_stdio.get_client("fake") is None
        assert tool_registry.get("mcp__fake__echo") is None
        assert _status_of(client, "fake")["connected"] is False


def test_connect_after_confirm_exposes_status_and_stderr(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        body = client.post(
            "/api/mcp/servers/fake/connect", json={"confirmed": True}).json()
        assert body["ok"] is True, body
        assert body["status"] == "connected"
        assert "mcp__fake__echo" in body["tools"]
        assert tool_registry.get("mcp__fake__echo") is not None
        detail = _status_of(client, "fake")
        assert detail["connected"] is True
        assert isinstance(detail["pid"], int)
        assert "mcp__fake__echo" in detail["tools"]
        assert detail["enabled"] is True
        tail: list[str] = []
        for _ in range(80):
            tail = _status_of(client, "fake")["stderr_tail"]
            if any("booting" in line for line in tail):
                break
            time.sleep(0.05)
        assert any("booting" in line for line in tail), tail


def test_disconnect_unregisters_and_persists_disabled(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        client.post("/api/mcp/servers/fake/connect", json={"confirmed": True})
        assert tool_registry.get("mcp__fake__echo") is not None
        body = client.post("/api/mcp/servers/fake/disconnect").json()
        assert body["disconnected"] is True
        assert tool_registry.get("mcp__fake__echo") is None
        detail = _status_of(client, "fake")
        assert detail["connected"] is False
        assert detail["enabled"] is False
        cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert cfg["mcp_servers"][0]["enabled"] is False


def test_connect_all_keeps_going_when_one_fails(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    broken = _spec(script, id="broken", executable=str(tmp_path / "nope.exe"))
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script), broken]})
        r = client.post("/api/mcp/servers/connect-all", json={"confirmed": True})
        assert r.status_code == 200
        assert r.json()["ok"] is True
        by_server = {item["server"]: item for item in r.json()["results"]}
        assert by_server["fake"]["ok"] is True
        assert by_server["broken"]["ok"] is False
        assert by_server["broken"]["status"] == "invalid"
        assert "不存在" in by_server["broken"]["error"]
        assert tool_registry.get("mcp__fake__echo") is not None
        assert _status_of(client, "broken")["last_error"]


def test_connect_unknown_server_does_not_raise(tmp_path, monkeypatch):
    with _client(tmp_path, monkeypatch) as client:
        r = client.post("/api/mcp/servers/nope/connect")
        assert r.status_code == 200
        body = r.json()
        assert body["ok"] is False
        assert body["status"] == "invalid"
        assert "不存在" in body["error"]


def test_config_put_keeps_mcp_servers(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        r = client.put("/api/config", json={"preferences": {"notes": "x"}})
        assert r.status_code == 200
        servers = client.get("/api/mcp/servers").json()["servers"]
        assert [item["server"] for item in servers] == ["fake"]
        cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
        assert cfg["mcp_servers"][0]["id"] == "fake"


def test_shutdown_closes_children(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        client.post("/api/mcp/servers/fake/connect", json={"confirmed": True})
        assert _status_of(client, "fake")["pid"]
    assert mcp_stdio.get_client("fake") is None
    assert tool_registry.get("mcp__fake__echo") is None


def test_put_changed_spec_disconnects_running_server(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        client.post("/api/mcp/servers/fake/connect", json={"confirmed": True})
        assert _status_of(client, "fake")["connected"] is True
        changed = _spec(script, args=[script, "--changed"])
        r = client.put("/api/mcp/servers", json={"servers": [changed]})
        assert r.json()["ok"] is True
        assert r.json()["disconnected"] == ["fake"]
        assert _status_of(client, "fake")["connected"] is False
        assert tool_registry.get("mcp__fake__echo") is None


def test_put_unchanged_spec_keeps_running_server(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        client.post("/api/mcp/servers/fake/connect", json={"confirmed": True})
        r = client.put("/api/mcp/servers", json={"servers": [_spec(script, label="新名字")]})
        assert r.json()["ok"] is True
        assert r.json()["disconnected"] == []
        assert _status_of(client, "fake")["connected"] is True


def _stored_env(tmp_path) -> dict:
    cfg = json.loads((tmp_path / "config.json").read_text(encoding="utf-8"))
    return cfg["mcp_servers"][0]["env"]


def test_put_empty_env_value_keeps_stored_secret(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-secret-value"})]})
        r = client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": ""})]})
        assert r.json()["ok"] is True, r.text
        assert _stored_env(tmp_path) == {"GITHUB_TOKEN": "ghp-secret-value"}
        assert "ghp-secret-value" not in r.text


def test_put_masked_env_value_keeps_stored_secret(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-secret-value"})]})
        r = client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "****alue"})]})
        assert r.json()["ok"] is True, r.text
        assert _stored_env(tmp_path) == {"GITHUB_TOKEN": "ghp-secret-value"}


def test_put_missing_env_field_keeps_stored_secret(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-secret-value"})]})
        spec = _spec(script, label="改个名字")
        spec.pop("env")
        r = client.put("/api/mcp/servers", json={"servers": [spec]})
        assert r.json()["ok"] is True, r.text
        assert _stored_env(tmp_path) == {"GITHUB_TOKEN": "ghp-secret-value"}
        assert _status_of(client, "fake")["label"] == "改个名字"


def test_put_dropped_env_key_removes_it(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-secret-value", "KEEP": "x"})]})
        r = client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"KEEP": "x"})]})
        assert r.json()["ok"] is True, r.text
        assert _stored_env(tmp_path) == {"KEEP": "x"}


def test_put_new_env_value_overrides_stored_secret(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-old"})]})
        r = client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-new"})]})
        assert r.json()["ok"] is True, r.text
        assert _stored_env(tmp_path) == {"GITHUB_TOKEN": "ghp-new"}


def test_status_env_masked_never_exposes_value(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={
            "servers": [_spec(script, env={"GITHUB_TOKEN": "ghp-secret-value"})]})
        detail = _status_of(client, "fake")
        assert detail["env_keys"] == ["GITHUB_TOKEN"]
        assert detail["env_masked"] == {"GITHUB_TOKEN": "****alue"}
        assert "ghp-secret-value" not in json.dumps(detail, ensure_ascii=False)
        assert detail["call_timeout_s"] == 20


def test_put_removed_server_disconnects_child(tmp_path, monkeypatch):
    script = _write_server(tmp_path)
    with _client(tmp_path, monkeypatch) as client:
        client.put("/api/mcp/servers", json={"servers": [_spec(script)]})
        client.post("/api/mcp/servers/fake/connect", json={"confirmed": True})
        assert _status_of(client, "fake")["connected"] is True
        client_obj = mcp_stdio.get_client("fake")
        assert client_obj is not None
        proc = client_obj.proc
        r = client.put("/api/mcp/servers", json={"servers": []})
        assert r.json()["ok"] is True, r.text
        assert r.json()["disconnected"] == ["fake"]
        assert mcp_stdio.get_client("fake") is None
        assert tool_registry.get("mcp__fake__echo") is None
        assert proc is not None and proc.returncode is not None
        assert client.get("/api/mcp/servers").json()["servers"] == []
