import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from http.server import ThreadingHTTPServer

import pytest

from backend.tools import mcp_discovery, mcp_http, mcp_stdio
from backend.tools.mcp_bridge import reset_mcp_tools


class _State:
    def __init__(self):
        self.projects = ["E:/demo/one"]
        self.calls = []
        self.sessions = []
        self.deleted = []


def _make_handler(state: _State):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def _encode(self, payload):
            body = json.dumps(payload, ensure_ascii=False)
            if "sse" in self.path:
                return ("data: " + body + "\n\n").encode("utf-8")
            return body.encode("utf-8")

        def _send(self, status, payload, session=None):
            raw = b"" if payload is None else self._encode(payload)
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            if payload is not None:
                self.send_header(
                    "Content-Type",
                    "text/event-stream" if "sse" in self.path else "application/json",
                )
            if session:
                self.send_header("mcp-session-id", session)
            self.end_headers()
            if raw:
                self.wfile.write(raw)

        def do_DELETE(self):
            state.deleted.append(self.headers.get("mcp-session-id"))
            self._send(200, {})

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            msg = json.loads(raw or b"{}")
            method = msg.get("method")
            mid = msg.get("id")
            if method == "initialize":
                session = "sess-%d" % (len(state.sessions) + 1)
                state.sessions.append(session)
                self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake http mcp", "version": "9.9"},
                }}, session=session)
                return
            if method == "notifications/initialized":
                self._send(202, None)
                return
            if method == "tools/list":
                self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                    {"name": "with_project", "description": "需要项目",
                     "inputSchema": {"type": "object",
                                     "properties": {"projectPath": {"type": "string"}}}},
                    {"name": "plain", "description": "无项目参数",
                     "inputSchema": {"type": "object", "properties": {}}},
                ]}})
                return
            if method == "tools/call":
                params = msg.get("params") or {}
                name = params.get("name")
                args = params.get("arguments") or {}
                state.calls.append((name, dict(args)))
                if name == "with_project" and not args.get("projectPath"):
                    text = (
                        "Unable to determine the target project for the current MCP tool call.\n"
                        " You may specify the project path via `projectPath` parameter when calling a tool. \n"
                        " Currently open projects: "
                        + json.dumps(
                            {"projects": [{"path": p} for p in state.projects]},
                            ensure_ascii=False)
                    )
                    self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                        "isError": True, "content": [{"type": "text", "text": text}]}})
                    return
                self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {
                    "isError": False,
                    "content": [{"type": "text",
                                 "text": "ok:" + str(args.get("projectPath") or "none")}],
                }})
                return
            self._send(200, {"jsonrpc": "2.0", "id": mid, "result": {}})

    return Handler


@pytest.fixture
def fake_http():
    state = _State()
    server = HTTPServer(("127.0.0.1", 0), _make_handler(state))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        yield base, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _spec(url, **extra):
    return {"id": "fake", "label": "fake", "transport": "http",
            "url": url, "call_timeout_s": 20, "enabled": True, **extra}


def test_parse_response_body_handles_json_and_sse():
    payload = {"jsonrpc": "2.0", "id": 1, "result": {"tools": []}}
    assert mcp_http.parse_response_body(200, "application/json", json.dumps(payload)) == payload
    sse = "event: message\ndata: " + json.dumps(payload) + "\n\n"
    assert mcp_http.parse_response_body(200, "text/event-stream", sse) == payload
    assert mcp_http.parse_response_body(202, "text/plain", "") == {}


def test_parse_open_projects_extracts_paths():
    text = ('Currently open projects: '
            '{"projects":[{"path":"E:/a"},{"path":"E:/b"}]}')
    assert mcp_http.parse_open_projects(text) == ["E:/a", "E:/b"]
    assert mcp_http.parse_open_projects("no hint here") == []
    assert mcp_http.parse_open_projects("Currently open projects: {\"projects\":[]}") == []


def test_normalize_url_fills_default_path():
    assert mcp_http.normalize_url("http://127.0.0.1:1234") == "http://127.0.0.1:1234/stream"
    assert mcp_http.normalize_url("http://127.0.0.1:1234/") == "http://127.0.0.1:1234/stream"
    assert mcp_http.normalize_url("http://127.0.0.1:1234/sse") == "http://127.0.0.1:1234/sse"
    assert mcp_http.normalize_url("") == ""
    with pytest.raises(ValueError):
        mcp_http.normalize_url("ftp://127.0.0.1:1")
    with pytest.raises(ValueError):
        mcp_http.normalize_url("127.0.0.1:1234")


def test_validate_spec_accepts_http_and_keeps_stdio_rules():
    spec = mcp_stdio.validate_spec(_spec("http://127.0.0.1:8080"), resolve=False)
    assert spec["transport"] == "http"
    assert spec["url"] == "http://127.0.0.1:8080/stream"
    assert spec["executable"] == ""
    with pytest.raises(ValueError):
        mcp_stdio.validate_spec({"id": "x", "transport": "sse", "url": "http://127.0.0.1:1"})
    with pytest.raises(ValueError):
        mcp_stdio.validate_spec({"id": "x", "executable": "cmd.exe", "args": ["/c", "dir"]})
    assert mcp_stdio.needs_confirm(spec) is False


def test_http_client_injects_project_path_when_single_project(fake_http):
    base, state = fake_http

    async def run():
        client = mcp_http.McpHttpClient(mcp_stdio.validate_spec(_spec(base), resolve=False))
        await client.initialize()
        await client.list_tools()
        result = await client.call("fake", "with_project", {})
        await client.close()
        return result

    result = asyncio.run(run())
    assert result["content"][0]["text"] == "ok:E:/demo/one"
    assert [call[1] for call in state.calls] == [{}, {"projectPath": "E:/demo/one"}]


def test_http_client_keeps_project_list_when_multiple_projects(fake_http):
    base, state = fake_http
    state.projects = ["E:/one", "E:/two"]

    async def run():
        client = mcp_http.McpHttpClient(mcp_stdio.validate_spec(_spec(base), resolve=False))
        await client.initialize()
        await client.list_tools()
        try:
            await client.call("fake", "with_project", {})
        except RuntimeError as exc:
            return str(exc)
        finally:
            await client.close()
        return ""

    message = asyncio.run(run())
    assert "Currently open projects" in message
    assert "E:/one" in message and "E:/two" in message
    assert message.index("E:/one") > 0


def test_http_client_parses_sse_endpoint(fake_http):
    base, _state = fake_http

    async def run():
        client = mcp_http.McpHttpClient(
            mcp_stdio.validate_spec(_spec(base + "/sse"), resolve=False))
        info = await client.initialize()
        tools = await client.list_tools()
        await client.close()
        return info, tools

    info, tools = asyncio.run(run())
    assert info["serverInfo"]["name"] == "fake http mcp"
    assert [tool["name"] for tool in tools] == ["with_project", "plain"]


def test_connect_server_registers_tools_for_http(fake_http):
    base, _state = fake_http
    reset_mcp_tools()

    async def run():
        result = await mcp_stdio.connect_server(
            _spec(base), data_dir=".", confirm=lambda _spec: True)
        status = mcp_stdio.status_list({"mcp_servers": [_spec(base)]})[0]
        disconnected = await mcp_stdio.disconnect_server("fake")
        return result, status, disconnected

    result, status, disconnected = asyncio.run(run())
    assert result["status"] == "connected"
    assert result["url"] == base + "/stream"
    assert set(result["tools"]) == {"mcp__fake__with_project", "mcp__fake__plain"}
    assert status["connected"] is True
    assert status["transport"] == "http"
    assert status["pid"] is None
    assert status["resolved_url"] == base + "/stream"
    assert disconnected is True
    reset_mcp_tools()


def test_parse_listening_ports_only_loopback():
    text = (
        "  TCP    127.0.0.1:64342        0.0.0.0:0              LISTENING       7872\n"
        "  TCP    0.0.0.0:5173           0.0.0.0:0              LISTENING       9001\n"
        "  TCP    192.168.1.9:8080       0.0.0.0:0              LISTENING       9002\n"
        "  TCP    [::1]:8000             [::]:0                 LISTENING       9003\n"
        "  UDP    127.0.0.1:9999          *:*                                    1111\n"
    )
    assert mcp_discovery.parse_listening_ports(text) == [5173, 8000, 64342]


def test_discover_servers_identifies_mcp_endpoint(fake_http):
    base, _state = fake_http
    port = int(base.rsplit(":", 1)[1])

    async def run():
        return await mcp_discovery.discover_servers(ports=[port])

    found = asyncio.run(run())
    assert len(found) == 1
    assert found[0]["url"] == base + "/stream"
    assert found[0]["name"] == "fake http mcp"
    assert found[0]["version"] == "9.9"


def test_discover_servers_ignores_non_mcp_port():
    async def run():
        return await mcp_discovery.discover_servers(ports=[9])

    assert asyncio.run(run()) == []


class _LegacyState:
    def __init__(self):
        self.projects = ["E:/demo/one"]
        self.calls = []
        self.queues = {}
        self.sessions = []


def _make_legacy_handler(state: _LegacyState):
    import queue as queue_module

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return

        def _chunk(self, text):
            raw = text.encode("utf-8")
            self.wfile.write(("%x\r\n" % len(raw)).encode("ascii") + raw + b"\r\n")
            self.wfile.flush()

        def do_GET(self):
            if not self.path.startswith("/sse"):
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            session = "sess-%d" % (len(state.sessions) + 1)
            state.sessions.append(session)
            box = queue_module.Queue()
            state.queues[session] = box
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                self._chunk(
                    "event: endpoint\ndata: /message?sessionId=%s\n\n" % session)
                while True:
                    try:
                        item = box.get(timeout=5)
                    except queue_module.Empty:
                        break
                    if item is None:
                        break
                    self._chunk("event: message\ndata: %s\n\n"
                                % json.dumps(item, ensure_ascii=False))
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                state.queues.pop(session, None)

        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            msg = json.loads(raw or b"{}")
            session = ""
            if "?" in self.path:
                for part in self.path.split("?", 1)[1].split("&"):
                    key, _, value = part.partition("=")
                    if key == "sessionId":
                        session = value
            box = state.queues.get(session)
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            if box is not None:
                self._reply(msg, box)

        def _reply(self, msg, box):
            method = msg.get("method")
            mid = msg.get("id")
            if method == "notifications/initialized":
                return
            if method == "initialize":
                box.put({"jsonrpc": "2.0", "id": mid, "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "fake legacy sse mcp", "version": "1.2"},
                }})
                return
            if method == "tools/list":
                box.put({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
                    {"name": "with_project", "description": "需要项目",
                     "inputSchema": {"type": "object",
                                     "properties": {"projectPath": {"type": "string"}}}},
                ]}})
                return
            if method == "tools/call":
                params = msg.get("params") or {}
                args = params.get("arguments") or {}
                state.calls.append((params.get("name"), dict(args)))
                if not args.get("projectPath"):
                    text = (
                        "Unable to determine the target project for the current MCP tool call.\n"
                        " Currently open projects: "
                        + json.dumps(
                            {"projects": [{"path": p} for p in state.projects]},
                            ensure_ascii=False))
                    box.put({"jsonrpc": "2.0", "id": mid, "result": {
                        "isError": True,
                        "content": [{"type": "text", "text": text}]}})
                    return
                box.put({"jsonrpc": "2.0", "id": mid, "result": {
                    "isError": False,
                    "content": [{"type": "text",
                                 "text": "ok:" + str(args.get("projectPath"))}]}})
                return
            box.put({"jsonrpc": "2.0", "id": mid, "result": {}})

    return Handler


@pytest.fixture
def legacy_sse():
    state = _LegacyState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _make_legacy_handler(state))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = "http://127.0.0.1:%d" % server.server_address[1]
    try:
        yield base, state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_http_candidates_prefers_matching_transport():
    sse = mcp_http.http_candidates("http://127.0.0.1:1/sse")
    assert sse[0] == ("http://127.0.0.1:1/sse", "sse")
    assert sse[1] == ("http://127.0.0.1:1/sse", "stream")
    assert sse[2] == ("http://127.0.0.1:1/stream", "stream")
    stream = mcp_http.http_candidates("http://127.0.0.1:1/stream")
    assert stream[0] == ("http://127.0.0.1:1/stream", "stream")
    assert stream[1] == ("http://127.0.0.1:1/sse", "sse")
    assert mcp_http.http_candidates("") == []
    assert mcp_http.http_mode_of("http://127.0.0.1:1/sse") == "sse"
    assert mcp_http.http_mode_of("http://127.0.0.1:1/stream") == "stream"


def test_legacy_sse_client_uses_event_stream(legacy_sse):
    base, state = legacy_sse

    async def run():
        client = mcp_http.McpHttpClient(
            {"id": "legacy", "url": base + "/sse", "call_timeout_s": 20}, mode="sse")
        info = await client.initialize()
        tools = await client.list_tools()
        result = await client.call("legacy", "with_project", {})
        await client.close()
        return info, tools, result

    info, tools, result = asyncio.run(run())
    assert info["serverInfo"]["name"] == "fake legacy sse mcp"
    assert [tool["name"] for tool in tools] == ["with_project"]
    assert result["content"][0]["text"] == "ok:E:/demo/one"
    assert [call[1] for call in state.calls] == [{}, {"projectPath": "E:/demo/one"}]


def test_connect_http_server_falls_back_to_legacy_sse(legacy_sse):
    base, _state = legacy_sse
    spec = {"id": "legacy", "url": base + "/stream",
            "call_timeout_s": 20, "enabled": True}

    async def run():
        client = await mcp_http.connect_http_server(spec)
        try:
            tools = await client.list_tools()
            return client.url, client.mode, tools
        finally:
            await client.close()

    url, mode, tools = asyncio.run(run())
    assert mode == "sse"
    assert url == base + "/sse"
    assert [tool["name"] for tool in tools] == ["with_project"]


def test_discover_servers_finds_legacy_sse_endpoint(legacy_sse):
    base, _state = legacy_sse
    port = int(base.rsplit(":", 1)[1])

    async def run():
        return await mcp_discovery.discover_servers(ports=[port])

    found = asyncio.run(run())
    assert len(found) == 1
    assert found[0]["url"] == base + "/sse"
    assert found[0]["transport"] == "sse"
    assert found[0]["name"] == "fake legacy sse mcp"
