import asyncio
import collections
import hashlib
import json
import logging

import httpx

from backend.tools.mcp_bridge import register_mcp_tool, unregister_mcp_server

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "deepcollab", "version": "1.0"}
STREAM_PATH = "/stream"
SSE_PATH = "/sse"
DEFAULT_PATH = STREAM_PATH
START_TIMEOUT_S = 60.0
CALL_TIMEOUT_S = 120.0
CALL_TIMEOUT_MAX_S = 600.0
CONNECT_TIMEOUT_S = 15.0
ERROR_TEXT_LIMIT = 2000
STDERR_BUFFER_LINES = 200
PROJECT_HINT = "Currently open projects:"
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


def parse_sse_messages(text: str) -> list[dict]:
    out: list[dict] = []
    for block in (text or "").split("\n\n"):
        data: list[str] = []
        for line in block.splitlines():
            if line.startswith("data:"):
                data.append(line[5:].strip())
        if not data:
            continue
        try:
            msg = json.loads("\n".join(data))
        except ValueError:
            continue
        if isinstance(msg, dict):
            out.append(msg)
    return out


def parse_response_body(status_code: int, content_type: str, text: str) -> dict:
    raw = (text or "").strip()
    if not raw:
        return {}
    if "text/event-stream" in (content_type or "").lower():
        messages = parse_sse_messages(raw)
        for msg in reversed(messages):
            if "result" in msg or "error" in msg:
                return msg
        return messages[0] if messages else {}
    try:
        value = json.loads(raw)
    except ValueError:
        messages = parse_sse_messages(raw)
        for msg in reversed(messages):
            if "result" in msg or "error" in msg:
                return msg
        return messages[0] if messages else {}
    return value if isinstance(value, dict) else {}


def normalize_url(raw) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    if not (text.startswith("http://") or text.startswith("https://")):
        raise ValueError(f"MCP 配置非法：地址需以 http:// 或 https:// 开头: {text}")
    try:
        url = httpx.URL(text)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"MCP 配置非法：地址无法解析: {text}") from exc
    if not url.host:
        raise ValueError(f"MCP 配置非法：地址缺少主机名: {text}")
    if url.path in ("", "/"):
        url = url.copy_with(path=DEFAULT_PATH)
    return str(url)


def is_loopback_url(raw) -> bool:
    try:
        host = (httpx.URL(str(raw or "")).host or "").strip("[]").lower()
    except (TypeError, ValueError):
        return False
    return host in LOOPBACK_HOSTS


def url_fingerprint(spec: dict) -> str:
    material = json.dumps({"url": spec.get("url") or ""}, sort_keys=True)
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def error_text(result) -> str:
    if not isinstance(result, dict):
        return json.dumps(result, ensure_ascii=False)
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if not isinstance(item, dict):
                parts.append(str(item))
                continue
            if item.get("type") == "text" and item.get("text") is not None:
                parts.append(str(item.get("text")))
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
        if parts:
            return "\n".join(parts)
    return json.dumps(result, ensure_ascii=False)


def parse_open_projects(text: str) -> list[str]:
    raw = text or ""
    start_at = raw.find(PROJECT_HINT)
    if start_at < 0:
        return []
    tail = raw[start_at + len(PROJECT_HINT):]
    begin = tail.find("{")
    if begin < 0:
        return []
    depth = 0
    for index in range(begin, len(tail)):
        char = tail[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth != 0:
                continue
            try:
                data = json.loads(tail[begin:index + 1])
            except ValueError:
                return []
            items = data.get("projects") if isinstance(data, dict) else None
            out: list[str] = []
            for item in items or []:
                if not isinstance(item, dict):
                    continue
                path = str(item.get("path") or "").strip()
                if path:
                    out.append(path)
            return out
    return []


def accepts_project_path(schema) -> bool:
    if not isinstance(schema, dict):
        return False
    props = schema.get("properties")
    return isinstance(props, dict) and "projectPath" in props


def _id_key(value) -> str:
    return str(value)


def http_mode_of(url: str) -> str:
    try:
        path = (httpx.URL(str(url or "")).path or "").rstrip("/").lower()
    except (TypeError, ValueError):
        return "stream"
    return "sse" if path.endswith(SSE_PATH) else "stream"


def http_candidates(url: str) -> list[tuple[str, str]]:
    raw = str(url or "").strip()
    if not raw:
        return []
    mode = http_mode_of(raw)
    out: list[tuple[str, str]] = [(raw, mode)]
    try:
        parsed = httpx.URL(raw)
    except (TypeError, ValueError):
        return out
    path = (parsed.path or "").rstrip("/")
    if mode == "sse":
        out.append((raw, "stream"))
        head = path[: -len(SSE_PATH)] if path.endswith(SSE_PATH) else path
        out.append((str(parsed.copy_with(path=head + STREAM_PATH)), "stream"))
    elif path in ("", STREAM_PATH):
        out.append((str(parsed.copy_with(path=SSE_PATH)), "sse"))
    else:
        out.append((raw, "sse"))
    return out


class LegacySseSession:
    def __init__(self, client: httpx.AsyncClient, url: str, timeout: float):
        self._client = client
        self._url = url
        self._timeout = timeout
        self._post_url = ""
        self._endpoint_ready = asyncio.Event()
        self._pending: dict[str, asyncio.Future] = {}
        self._task: asyncio.Task | None = None
        self._error: BaseException | None = None

    @property
    def post_url(self) -> str:
        return self._post_url

    async def start(self, timeout: float) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._read_stream())
        try:
            await self._wait_endpoint(timeout)
        except BaseException:
            await self.close()
            raise

    async def close(self) -> None:
        task = self._task
        self._task = None
        if task is not None and not task.done():
            task.cancel()
        if task is not None:
            await asyncio.gather(task, return_exceptions=True)
        self._fail_pending(RuntimeError(f"MCP SSE 会话已关闭: {self._url}"))

    async def request(self, payload: dict, timeout: float) -> dict:
        if self._error is not None:
            raise RuntimeError(f"MCP SSE 连接已断开 {self._url}: {self._error}")
        if not self._post_url:
            await self._wait_endpoint(timeout)
        method = str(payload.get("method") or "")
        req_id = payload.get("id")
        future: asyncio.Future | None = None
        if req_id is not None:
            future = asyncio.get_running_loop().create_future()
            self._pending[_id_key(req_id)] = future
        try:
            resp = await self._client.post(
                self._post_url,
                headers={"Content-Type": "application/json"},
                json=payload, timeout=timeout)
        except httpx.TimeoutException:
            self._drop(req_id)
            raise RuntimeError(
                f"MCP SSE 发送超时 {method}（>{timeout:.0f}s）: {self._post_url}") from None
        except httpx.HTTPError as exc:
            self._drop(req_id)
            raise RuntimeError(
                f"MCP SSE 发送失败 {method}（{self._post_url}）: {exc}") from exc
        if resp.status_code >= 400:
            self._drop(req_id)
            detail = (resp.text or "").strip()[:ERROR_TEXT_LIMIT]
            raise RuntimeError(
                f"MCP SSE HTTP {resp.status_code} {method}: {detail}"
                f"（地址 {self._post_url}）")
        if future is None:
            return {}
        body = (resp.text or "").strip()
        if body:
            direct = parse_response_body(
                resp.status_code, resp.headers.get("content-type", ""), body)
            if isinstance(direct, dict) and direct.get("id") is not None:
                self._drop(req_id)
                return direct
        try:
            return await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self._drop(req_id)
            raise RuntimeError(
                f"MCP SSE 响应超时 {method}（>{timeout:.0f}s）: {self._url}") from None

    def _drop(self, req_id) -> None:
        if req_id is None:
            return
        future = self._pending.pop(_id_key(req_id), None)
        if future is not None and not future.done():
            future.cancel()

    def _fail_pending(self, exc: BaseException) -> None:
        pending = list(self._pending.values())
        self._pending.clear()
        for future in pending:
            if not future.done():
                future.set_exception(exc)

    async def _wait_endpoint(self, timeout: float) -> None:
        try:
            await asyncio.wait_for(self._endpoint_ready.wait(), timeout)
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"MCP SSE 建流后未收到 endpoint 事件（>{timeout:.0f}s）: {self._url}"
            ) from None
        if not self._post_url:
            raise RuntimeError(
                f"MCP SSE 建流失败 {self._url}: "
                f"{self._error or '未提供消息地址'}")

    def _set_endpoint(self, data: str) -> None:
        raw = (data or "").strip()
        if not raw:
            return
        try:
            self._post_url = str(httpx.URL(self._url).join(raw))
        except (TypeError, ValueError):
            return
        self._endpoint_ready.set()

    def _dispatch(self, name: str, data: str) -> None:
        event = (name or "message").strip()
        if event == "endpoint":
            self._set_endpoint(data)
            return
        if event != "message":
            return
        try:
            msg = json.loads(data)
        except ValueError:
            return
        if not isinstance(msg, dict):
            return
        req_id = msg.get("id")
        if req_id is None:
            return
        future = self._pending.pop(_id_key(req_id), None)
        if future is not None and not future.done():
            future.set_result(msg)

    async def _read_stream(self) -> None:
        headers = {"Accept": "text/event-stream", "Cache-Control": "no-cache"}
        name = ""
        lines: list[str] = []
        try:
            async with self._client.stream(
                "GET", self._url, headers=headers,
                timeout=httpx.Timeout(self._timeout, read=None),
            ) as resp:
                if resp.status_code != 200:
                    await resp.aread()
                    detail = (resp.text or "").strip()[:ERROR_TEXT_LIMIT]
                    raise RuntimeError(
                        f"MCP SSE 建流返回 HTTP {resp.status_code}: {detail}")
                async for line in resp.aiter_lines():
                    if line:
                        if line.startswith(":"):
                            continue
                        field, _, value = line.partition(":")
                        if value.startswith(" "):
                            value = value[1:]
                        if field == "event":
                            name = value
                        elif field == "data":
                            lines.append(value)
                        continue
                    if lines:
                        self._dispatch(name, "\n".join(lines))
                    name = ""
                    lines = []
        except asyncio.CancelledError:
            raise
        except BaseException as exc:
            self._error = exc
            logger.debug("MCP SSE 流结束 %s: %s", self._url, exc)
        finally:
            self._endpoint_ready.set()
            self._fail_pending(RuntimeError(f"MCP SSE 连接已结束: {self._url}"))


class McpHttpClient:
    def __init__(self, spec: dict, data_dir: str = "", mode: str = "stream"):
        self.spec = spec
        self.server_id = spec["id"]
        self.data_dir = data_dir
        self.url = str(spec.get("url") or "")
        self.mode = "sse" if str(mode or "").strip().lower() == "sse" else "stream"
        self.ready = False
        self.registered: list[str] = []
        self.stderr_tail: collections.deque = collections.deque(
            maxlen=STDERR_BUFFER_LINES)
        self.server_info: dict = {}
        self._client: httpx.AsyncClient | None = None
        self._sse: LegacySseSession | None = None
        self._session_id: str | None = None
        self._next_id = 0
        self._schemas: dict[str, dict] = {}
        self._lock = asyncio.Lock()

    @property
    def alive(self) -> bool:
        return self._client is not None

    @property
    def pid(self):
        return None

    @property
    def proc(self):
        return None

    def _timeout(self) -> float:
        try:
            limit = float(self.spec.get("call_timeout_s") or CALL_TIMEOUT_S)
        except (TypeError, ValueError):
            limit = CALL_TIMEOUT_S
        if limit <= 0 or limit > CALL_TIMEOUT_MAX_S:
            limit = CALL_TIMEOUT_S
        return limit

    async def open(self) -> None:
        if self._client is not None:
            return
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(self._timeout(), connect=CONNECT_TIMEOUT_S))

    async def _open_sse(self) -> None:
        client = self._client
        if client is None:
            raise RuntimeError(f"MCP 服务未启动: {self.server_id}")
        if self._sse is not None:
            return
        session = LegacySseSession(client, self.url, self._timeout())
        self._sse = session
        try:
            await session.start(START_TIMEOUT_S)
        except BaseException:
            self._sse = None
            raise

    async def close(self) -> None:
        client = self._client
        session = self._sse
        self._client = None
        self._sse = None
        self.ready = False
        self._session_id = None
        if session is not None:
            try:
                await session.close()
            except Exception:
                logger.debug("MCP %s SSE 会话关闭异常", self.server_id)
        if client is None:
            return
        try:
            await client.aclose()
        except Exception:
            logger.debug("MCP %s HTTP 会话关闭异常", self.server_id)

    def _alloc_id(self) -> int:
        self._next_id += 1
        return self._next_id

    async def _send(self, payload: dict, timeout: float) -> dict:
        if self.mode == "sse":
            session = self._sse
            if session is None:
                raise RuntimeError(f"MCP SSE 会话未建立: {self.server_id}")
            return await session.request(payload, timeout)
        client = self._client
        if client is None:
            raise RuntimeError(f"MCP 服务未启动: {self.server_id}")
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["mcp-session-id"] = self._session_id
        method = str(payload.get("method") or "")
        try:
            async with self._lock:
                resp = await client.post(
                    self.url, headers=headers, json=payload, timeout=timeout)
        except httpx.TimeoutException:
            raise RuntimeError(
                f"MCP 请求超时 {self.server_id}/{method}（>{timeout:.0f}s）") from None
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"MCP 连接失败 {self.server_id}（{self.url}）: {exc}") from exc
        session_id = resp.headers.get("mcp-session-id")
        if session_id:
            self._session_id = session_id
        if resp.status_code >= 400:
            detail = (resp.text or "").strip()[:ERROR_TEXT_LIMIT]
            if resp.status_code == 405:
                detail = detail or "该地址不接受 POST，Streamable HTTP 常见路径为 /stream"
            if resp.status_code == 404 and self._session_id:
                detail = ((detail + "；") if detail else "") + \
                    "会话可能已失效（IDE 重启或超时），请断开后重新连接"
            raise RuntimeError(
                f"MCP HTTP {resp.status_code} {self.server_id}/{method}: {detail}"
                f"（地址 {self.url}）")
        if payload.get("id") is None:
            return {}
        msg = parse_response_body(
            resp.status_code, resp.headers.get("content-type", ""), resp.text)
        if not msg:
            raise RuntimeError(f"MCP 响应无法解析 {self.server_id}/{method}")
        return msg

    async def notify(self, method: str, params: dict | None = None) -> None:
        payload: dict = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._send(payload, self._timeout())

    async def request(self, method: str, params: dict | None = None,
                      timeout: float | None = None):
        limit = float(timeout if timeout is not None else self._timeout())
        payload: dict = {"jsonrpc": "2.0", "id": self._alloc_id(), "method": method}
        if params is not None:
            payload["params"] = params
        msg = await self._send(payload, limit)
        error = msg.get("error")
        if isinstance(error, dict):
            text = error.get("message") or json.dumps(error, ensure_ascii=False)
            raise RuntimeError(f"MCP 错误 {self.server_id}/{method}: {text}")
        return msg.get("result")

    async def initialize(self) -> dict:
        await self.open()
        if self.mode == "sse":
            await self._open_sse()
        result = await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": CLIENT_INFO,
            },
            timeout=START_TIMEOUT_S,
        )
        await self.notify("notifications/initialized")
        self.server_info = result if isinstance(result, dict) else {}
        return self.server_info

    async def list_tools(self) -> list[dict]:
        result = await self.request("tools/list", {})
        raw = result.get("tools") if isinstance(result, dict) else None
        out: list[dict] = []
        for item in raw or []:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            out.append(item)
            schema = item.get("inputSchema")
            if isinstance(schema, dict):
                self._schemas[name] = schema
        return out

    async def _call_tool(self, tool: str, arguments: dict) -> dict:
        result = await self.request(
            "tools/call", {"name": tool, "arguments": dict(arguments or {})})
        return result if isinstance(result, dict) else {"content": result}

    async def call(self, server: str, tool: str, arguments: dict):
        args = dict(arguments or {})
        result = await self._call_tool(tool, args)
        if not result.get("isError"):
            return result
        text = error_text(result)
        missing = not str(args.get("projectPath") or "").strip()
        if missing and accepts_project_path(self._schemas.get(tool)):
            projects = parse_open_projects(text)
            if len(projects) == 1:
                retry_args = dict(args)
                retry_args["projectPath"] = projects[0]
                retried = await self._call_tool(tool, retry_args)
                if not retried.get("isError"):
                    return retried
                text = error_text(retried)
        raise RuntimeError(
            f"MCP 工具返回错误 {server}/{tool}: {text[:ERROR_TEXT_LIMIT]}")


def validate_http_spec(spec: dict) -> dict:
    url = normalize_url(spec.get("url"))
    try:
        timeout = float(spec.get("call_timeout_s", CALL_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout = CALL_TIMEOUT_S
    if timeout <= 0 or timeout > CALL_TIMEOUT_MAX_S:
        timeout = CALL_TIMEOUT_S
    return {
        "id": str(spec.get("id") or "").strip(),
        "label": str(spec.get("label") or spec.get("id") or ""),
        "transport": "http",
        "url": url,
        "executable": "",
        "args": [],
        "env": {},
        "call_timeout_s": timeout,
        "enabled": bool(spec.get("enabled")),
    }


def describe_http_spec(spec: dict) -> str:
    return (
        f"MCP 服务「{spec.get('id')}」将连接 HTTP 端点：\n"
        f"地址：{spec.get('url') or '（留空，连接时自动发现本机 MCP 端点）'}\n"
        f"传输：自动适配 Streamable HTTP（{STREAM_PATH}）与旧版 SSE（{SSE_PATH}）"
    )


async def connect_http_server(spec: dict, data_dir: str = "") -> McpHttpClient:
    from backend.tools import mcp_discovery

    configured = str(spec.get("url") or "").strip()
    if configured:
        try:
            configured = normalize_url(configured)
        except ValueError:
            pass
    attempted: list[str] = []
    last_error: Exception | None = None

    async def attempt(url: str, mode: str) -> McpHttpClient | None:
        nonlocal last_error
        key = f"{mode} {url}"
        if not url or key in attempted:
            return None
        attempted.append(key)
        client = McpHttpClient({**spec, "url": url}, data_dir, mode=mode)
        try:
            await client.initialize()
            return client
        except asyncio.CancelledError:
            await client.close()
            raise
        except Exception as exc:
            last_error = exc
            await client.close()
            return None

    for url, mode in http_candidates(configured):
        found = await attempt(url, mode)
        if found is not None:
            return found
    if not configured or is_loopback_url(configured):
        for item in await mcp_discovery.discover_servers():
            found = await attempt(
                str(item.get("url") or ""),
                str(item.get("transport") or "stream"))
            if found is not None:
                return found
    if last_error is not None:
        raise RuntimeError(
            f"MCP 服务 {spec.get('id')} 连接失败（已尝试 {len(attempted) or 1} 个地址）: "
            f"{last_error}") from last_error
    raise RuntimeError(
        f"MCP 服务 {spec.get('id')} 未发现可用地址，请检查 IDE 的 MCP Server 是否已启用")
