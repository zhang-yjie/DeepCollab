import asyncio
import collections
import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import sys
from typing import Any

from backend.tools.mcp_bridge import register_mcp_tool, unregister_mcp_server

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "deepcollab", "version": "1.0"}
MAX_LINE_BYTES = 4 * 1024 * 1024
MAX_ARG_LEN = 4096
STDERR_BUFFER_LINES = 200
ERROR_TEXT_LIMIT = 2000
START_TIMEOUT_S = 60.0
CALL_TIMEOUT_S = 120.0
CALL_TIMEOUT_MAX_S = 600.0
CLOSE_GRACE_S = 5.0

ALLOWED_EXECUTABLES = frozenset({
    "npx", "npm", "node", "uvx", "uv", "python", "python3", "py",
})

DENIED_EXECUTABLES = frozenset({
    "cmd", "powershell", "pwsh", "bash", "sh", "zsh", "dash", "fish", "ksh",
    "cscript", "wscript", "mshta", "rundll32", "regsvr32", "wsl",
})

ENV_ALLOWLIST = (
    "PATH", "PATHEXT", "COMSPEC", "SystemRoot", "SYSTEMDRIVE", "windir",
    "TEMP", "TMP", "USERPROFILE", "HOMEDRIVE", "HOMEPATH", "HOME",
    "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "LANG", "LC_ALL",
    "PYTHONIOENCODING", "PYTHONUTF8",
)

_SENSITIVE_ENV = re.compile(
    r"KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|SESSION|PRIVATE",
    re.I,
)
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
_SERVER_ID = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_EXEC_META = frozenset('"\'&|<>`$\n\r\x00*?!;')


def _default_data_dir() -> str:
    from backend.config import get_data_dir

    return get_data_dir()


def _is_sensitive_env(key: str) -> bool:
    return key.startswith("SUPERGUY_") or bool(_SENSITIVE_ENV.search(key))


def _exe_stem(path: str) -> str:
    stem, _ = os.path.splitext(os.path.basename(path or ""))
    return stem.lower()


def check_executable_shape(name: str) -> str:
    raw = (name or "").strip()
    if not raw:
        raise ValueError("MCP 启动失败：executable 不能为空")
    if any(ch in raw for ch in _EXEC_META):
        raise ValueError(f"MCP 启动失败：executable 含 shell 元字符，不接受命令字符串: {raw}")
    return raw


def resolve_executable(name: str) -> str:
    raw = check_executable_shape(name)
    listed = "/" in raw or "\\" in raw or os.path.isabs(raw)
    candidate = os.path.abspath(raw) if listed else shutil.which(raw)
    if not candidate:
        raise ValueError(f"MCP 启动失败：找不到可执行文件 {raw}")
    path = os.path.abspath(candidate)
    if not os.path.isfile(path):
        raise ValueError(f"MCP 启动失败：可执行文件不存在 {path}")
    stem = _exe_stem(path)
    if stem in DENIED_EXECUTABLES:
        raise ValueError(
            f"MCP 启动失败：禁止使用壳程序/解释器 {stem}（args 会被当命令执行）")
    if stem not in ALLOWED_EXECUTABLES:
        raise ValueError(
            f"MCP 启动失败：运行时不在白名单 {stem}（允许 {sorted(ALLOWED_EXECUTABLES)}）")
    return path


def check_args(args) -> list[str]:
    if args is None:
        return []
    if not isinstance(args, (list, tuple)):
        raise ValueError("MCP 启动失败：args 必须是字符串数组，不接受整条命令字符串")
    out: list[str] = []
    for item in args:
        if not isinstance(item, str):
            raise ValueError("MCP 启动失败：args 每一项都必须是字符串")
        if len(item) > MAX_ARG_LEN:
            raise ValueError("MCP 启动失败：args 单项过长")
        if "\n" in item or "\r" in item or "\x00" in item:
            raise ValueError("MCP 启动失败：args 不得含换行或空字符")
        out.append(item)
    return out


def build_env(extra: dict | None = None) -> dict:
    env: dict[str, str] = {}
    for key in ENV_ALLOWLIST:
        if _is_sensitive_env(key):
            continue
        value = os.environ.get(key)
        if value is not None:
            env[key] = value
    if extra is not None and not isinstance(extra, dict):
        raise ValueError("MCP 启动失败：env 必须是对象")
    for raw_key, raw_value in (extra or {}).items():
        key = str(raw_key or "").strip()
        if not _ENV_NAME.match(key):
            raise ValueError(f"MCP 启动失败：环境变量名非法 {raw_key!r}")
        if isinstance(raw_value, (dict, list, tuple, set)):
            raise ValueError(f"MCP 启动失败：环境变量值必须是字符串 {key}")
        env[key] = str(raw_value)
    return env


def validate_spec(spec: dict, *, resolve: bool = True) -> dict:
    if not isinstance(spec, dict):
        raise ValueError("MCP 配置必须是对象")
    server_id = str(spec.get("id") or "").strip()
    if not _SERVER_ID.match(server_id):
        raise ValueError(
            f"MCP 配置非法：id 只允许字母数字下划线连字符（1-64）: {server_id!r}")
    transport = str(spec.get("transport") or "stdio").strip().lower()
    if transport not in ("stdio", "http"):
        raise ValueError(
            f"MCP 配置非法：transport 只支持 stdio 或 http，收到 {transport}: {server_id}")
    if transport == "http":
        from backend.tools.mcp_http import validate_http_spec

        return validate_http_spec({**spec, "id": server_id})
    raw_executable = str(spec.get("executable") or "")
    executable = (
        resolve_executable(raw_executable) if resolve
        else check_executable_shape(raw_executable)
    )
    args = check_args(spec.get("args"))
    env = spec.get("env") or {}
    build_env(env)
    try:
        timeout = float(spec.get("call_timeout_s", CALL_TIMEOUT_S))
    except (TypeError, ValueError):
        timeout = CALL_TIMEOUT_S
    if timeout <= 0 or timeout > CALL_TIMEOUT_MAX_S:
        timeout = CALL_TIMEOUT_S
    return {
        "id": server_id,
        "label": str(spec.get("label") or server_id),
        "transport": "stdio",
        "executable": executable,
        "args": args,
        "env": {str(k): str(v) for k, v in env.items()},
        "call_timeout_s": timeout,
        "enabled": bool(spec.get("enabled")),
    }


def fingerprint(spec: dict) -> str:
    if str(spec.get("transport") or "stdio") == "http":
        from backend.tools.mcp_http import url_fingerprint

        return url_fingerprint(spec)
    material = json.dumps(
        {
            "executable": spec.get("executable"),
            "args": spec.get("args"),
            "env_keys": sorted(str(k) for k in (spec.get("env") or {})),
        },
        ensure_ascii=False,
        sort_keys=True,
    )
    return hashlib.sha256(material.encode("utf-8")).hexdigest()[:16]


def describe_spec(spec: dict) -> str:
    if str(spec.get("transport") or "stdio") == "http":
        from backend.tools.mcp_http import describe_http_spec

        return describe_http_spec(spec)
    env_keys = sorted((spec.get("env") or {}).keys())
    return (
        f"MCP 服务「{spec.get('id')}」请求启动本地子进程，请确认：\n"
        f"可执行文件：{spec.get('executable')}\n"
        f"参数：{json.dumps(spec.get('args') or [], ensure_ascii=False)}\n"
        f"环境变量：{', '.join(env_keys) if env_keys else '（无自定义，仅继承白名单键）'}"
    )


def server_cwd(data_dir: str, server_id: str) -> str:
    path = os.path.join(data_dir or _default_data_dir(), "mcp", server_id)
    os.makedirs(path, exist_ok=True)
    return path


async def _kill_tree(proc) -> None:
    try:
        if sys.platform == "win32":
            killer = await asyncio.create_subprocess_exec(
                "taskkill", "/pid", str(proc.pid), "/T", "/F",
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            await asyncio.wait_for(killer.wait(), timeout=10)
        else:
            proc.kill()
        await asyncio.wait_for(proc.wait(), timeout=5)
    except (OSError, asyncio.TimeoutError, ProcessLookupError):
        pass


class McpStdioClient:
    def __init__(self, spec: dict, data_dir: str = ""):
        self.spec = spec
        self.server_id = spec["id"]
        self.data_dir = data_dir or _default_data_dir()
        self.proc = None
        self.argv: list[str] = []
        self.ready = False
        self.registered: list[str] = []
        self.stderr_tail: collections.deque = collections.deque(
            maxlen=STDERR_BUFFER_LINES)
        self._pending: dict[int, asyncio.Future] = {}
        self._next_id = 0
        self._reader = None
        self._stderr_task = None

    @property
    def alive(self) -> bool:
        return self.proc is not None and self.proc.returncode is None

    @property
    def pid(self):
        return self.proc.pid if self.proc is not None else None

    async def start(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            return
        cwd = server_cwd(self.data_dir, self.server_id)
        env = build_env(self.spec.get("env"))
        argv = [self.spec["executable"], *self.spec["args"]]
        try:
            self.proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=cwd,
                env=env,
                limit=MAX_LINE_BYTES,
                start_new_session=True,
            )
        except OSError as exc:
            raise RuntimeError(f"MCP 服务启动失败 {self.server_id}: {exc}") from exc
        self.argv = argv
        await self._register_self()
        self._reader = asyncio.ensure_future(self._read_loop())
        self._stderr_task = asyncio.ensure_future(self._drain_stderr())

    async def _register_self(self) -> None:
        try:
            from backend.orchestration.orphan_procs import MCP_REG_NAME, register_command_proc

            await register_command_proc(
                self.data_dir,
                self.proc.pid,
                f"mcp:{self.server_id}",
                " ".join(self.argv),
                name=MCP_REG_NAME,
            )
        except Exception as exc:
            logger.warning(
                "MCP %s 子进程登记失败（后端异常退出后该进程可能残留）: %s",
                self.server_id, exc,
            )

    async def _unregister_self(self, pid: int) -> None:
        try:
            from backend.orchestration.orphan_procs import MCP_REG_NAME, unregister_command_proc

            await unregister_command_proc(self.data_dir, pid, name=MCP_REG_NAME)
        except Exception as exc:
            logger.debug("MCP %s 子进程注销失败: %s", self.server_id, exc)

    def _alloc_id(self) -> int:
        self._next_id += 1
        return self._next_id

    def _fail_all(self, reason: str) -> None:
        for future in list(self._pending.values()):
            if not future.done():
                future.set_exception(RuntimeError(reason))
        self._pending.clear()

    async def _read_loop(self) -> None:
        stream = self.proc.stdout
        try:
            while True:
                try:
                    line = await stream.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    self._fail_all(f"MCP 响应单行超出上限: {self.server_id}")
                    return
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    logger.debug("MCP %s 收到非法 JSON 行，已丢弃", self.server_id)
                    continue
                if isinstance(msg, dict) and msg.get("id") is not None:
                    self._dispatch(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.debug("MCP %s 读取循环异常: %s", self.server_id, exc)
        finally:
            self._fail_all(f"MCP 服务连接已断开: {self.server_id}")

    def _dispatch(self, msg: dict) -> None:
        key = msg.get("id")
        if isinstance(key, str) and key.isdigit():
            key = int(key)
        future = self._pending.pop(key, None)
        if future is not None and not future.done():
            future.set_result(msg)

    async def _drain_stderr(self) -> None:
        stream = self.proc.stderr
        try:
            while True:
                try:
                    line = await stream.readline()
                except (ValueError, asyncio.LimitOverrunError):
                    return
                if not line:
                    return
                text = line.decode("utf-8", errors="replace").rstrip()
                if text:
                    self.stderr_tail.append(text[:2000])
        except asyncio.CancelledError:
            raise
        except Exception:
            return

    async def _write(self, payload: dict) -> None:
        if self.proc is None or self.proc.returncode is not None:
            raise RuntimeError(f"MCP 服务未运行: {self.server_id}")
        data = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        if len(data) > MAX_LINE_BYTES:
            raise ValueError(f"MCP 单条消息超过上限: {self.server_id}")
        try:
            self.proc.stdin.write(data)
            await self.proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError) as exc:
            raise RuntimeError(f"MCP 服务管道已断开: {self.server_id}") from exc

    async def notify(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            payload["params"] = params
        await self._write(payload)

    async def request(self, method: str, params: dict | None = None,
                      timeout: float | None = None) -> Any:
        limit = self.spec.get("call_timeout_s") or CALL_TIMEOUT_S
        if timeout is not None:
            limit = timeout
        req_id = self._alloc_id()
        future = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            payload["params"] = params
        try:
            await self._write(payload)
            msg = await asyncio.wait_for(future, timeout=float(limit))
        except asyncio.TimeoutError:
            raise RuntimeError(
                f"MCP 请求超时 {self.server_id}/{method}（>{float(limit):.0f}s）") from None
        finally:
            self._pending.pop(req_id, None)
        error = msg.get("error")
        if isinstance(error, dict):
            text = error.get("message") or json.dumps(error, ensure_ascii=False)
            raise RuntimeError(f"MCP 错误 {self.server_id}/{method}: {text}")
        return msg.get("result")

    async def initialize(self) -> dict:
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
        return result if isinstance(result, dict) else {}

    async def list_tools(self) -> list[dict]:
        result = await self.request("tools/list", {})
        raw = result.get("tools") if isinstance(result, dict) else None
        out = []
        for item in raw or []:
            if isinstance(item, dict) and str(item.get("name") or "").strip():
                out.append(item)
        return out

    async def call(self, server: str, tool: str, arguments: dict) -> Any:
        result = await self.request(
            "tools/call", {"name": tool, "arguments": dict(arguments or {})})
        if isinstance(result, dict) and result.get("isError"):
            raise RuntimeError(
                f"MCP 工具返回错误 {server}/{tool}: "
                f"{json.dumps(result.get('content'), ensure_ascii=False)[:ERROR_TEXT_LIMIT]}")
        return result

    async def close(self) -> None:
        proc = self.proc
        self.proc = None
        if proc is None:
            return
        try:
            if proc.stdin is not None and not proc.stdin.is_closing():
                proc.stdin.close()
        except (OSError, RuntimeError):
            pass
        try:
            await asyncio.wait_for(proc.wait(), timeout=CLOSE_GRACE_S)
        except asyncio.TimeoutError:
            await _kill_tree(proc)
        tasks = [t for t in (self._reader, self._stderr_task) if t is not None]
        for task in tasks:
            if not task.done():
                task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._reader = None
        self._stderr_task = None
        self._fail_all(f"MCP 服务已关闭: {self.server_id}")
        await self._unregister_self(proc.pid)


_clients: dict[str, McpStdioClient] = {}
_approvals: dict[str, str] = {}
_last_errors: dict[str, str] = {}


def needs_confirm(spec: dict) -> bool:
    if str(spec.get("transport") or "stdio") == "http":
        return False
    return _approvals.get(spec["id"]) != fingerprint(spec)


def remember_approval(spec: dict) -> None:
    _approvals[spec["id"]] = fingerprint(spec)


def remember_error(server_id: str, message: str) -> None:
    key = (server_id or "").strip()
    if key:
        _last_errors[key] = str(message or "")


def find_spec(cfg: dict, server_id: str) -> dict:
    wanted = (server_id or "").strip()
    for spec in (cfg or {}).get("mcp_servers") or []:
        if isinstance(spec, dict) and str(spec.get("id") or "").strip() == wanted:
            return spec
    raise ValueError(f"MCP 配置不存在: {wanted}")


def _mask_env_value(value) -> str:
    from backend.config import mask_secret

    return mask_secret(value)


def _status_item(server_id: str, spec: dict) -> dict:
    client = _clients.get(server_id)
    transport = str(spec.get("transport") or "stdio")
    proc = getattr(client, "proc", None)
    alive = bool(client is not None and client.ready
                 and getattr(client, "alive", False))
    last_error = _last_errors.get(server_id, "")
    if client is not None and proc is not None and proc.returncode is not None and not alive:
        last_error = last_error or f"进程已退出（code={proc.returncode}）"
    item = {
        "server": server_id,
        "label": str(spec.get("label") or server_id),
        "enabled": bool(spec.get("enabled")),
        "transport": transport,
        "call_timeout_s": spec.get("call_timeout_s") or CALL_TIMEOUT_S,
        "env_keys": sorted(str(key) for key in (spec.get("env") or {})),
        "env_masked": {
            str(key): _mask_env_value(value)
            for key, value in (spec.get("env") or {}).items()
        },
        "connected": alive,
        "pid": getattr(client, "pid", None) if alive else None,
        "url": "",
        "resolved_url": "",
        "executable": "",
        "args": [],
        "tools": list(client.registered) if alive else [],
        "stderr_tail": list(client.stderr_tail) if client is not None else [],
        "last_error": last_error,
    }
    if transport == "http":
        item["url"] = str(spec.get("url") or "")
        item["resolved_url"] = (
            str(getattr(client, "url", "") or "") if client is not None else ""
        )
    else:
        item["executable"] = str(spec.get("executable") or "")
        item["args"] = [str(value) for value in (spec.get("args") or [])]
    return item


def status_list(cfg: dict) -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    for spec in (cfg or {}).get("mcp_servers") or []:
        if not isinstance(spec, dict):
            continue
        server_id = str(spec.get("id") or "").strip()
        if not server_id or server_id in seen:
            continue
        seen.add(server_id)
        out.append(_status_item(server_id, spec))
    for server_id, client in _clients.items():
        if server_id not in seen:
            out.append(_status_item(server_id, client.spec))
    return out


async def _default_confirm(spec: dict) -> bool:
    from backend.core.context import request_external_access

    return await request_external_access(
        "mcp_stdio", spec["executable"], message_override=describe_spec(spec))


async def _safe_close(client: McpStdioClient) -> None:
    proc = client.proc
    try:
        await client.close()
        return
    except BaseException:
        pass
    if proc is not None and proc.returncode is None:
        try:
            proc.kill()
        except (OSError, ProcessLookupError):
            pass


async def connect_server(spec: dict, *, data_dir: str = "", confirm=None) -> dict:
    normalized = validate_spec(spec)
    server_id = normalized["id"]
    transport = normalized["transport"]
    running = _clients.pop(server_id, None)
    if running is not None:
        if running.ready and running.alive:
            _clients[server_id] = running
            return {
                "server": server_id,
                "status": "already_connected",
                "tools": list(running.registered),
                "url": str(getattr(running, "url", "") or ""),
            }
        await _safe_close(running)
    mark = fingerprint(normalized)
    if needs_confirm(normalized):
        checker = confirm or _default_confirm
        verdict = checker(normalized)
        if inspect.isawaitable(verdict):
            verdict = await verdict
        if not verdict:
            raise PermissionError(
                f"MCP 服务 {server_id} 未获用户确认，已拒绝启动")
        _approvals[server_id] = mark
    unregister_mcp_server(server_id)
    client = None
    try:
        if transport == "http":
            from backend.tools.mcp_http import connect_http_server

            client = await connect_http_server(normalized, data_dir)
        else:
            client = McpStdioClient(normalized, data_dir)
            await client.start()
            await client.initialize()
        tools = await client.list_tools()
    except BaseException:
        unregister_mcp_server(server_id)
        if client is not None:
            await _safe_close(client)
        raise
    skipped: list[dict] = []
    for item in tools:
        try:
            tool = register_mcp_tool(
                server_id,
                str(item.get("name")),
                description=str(item.get("description") or ""),
                input_schema=item.get("inputSchema") if isinstance(
                    item.get("inputSchema"), dict) else None,
                invoker=client.call,
            )
        except ValueError as exc:
            skipped.append({"tool": str(item.get("name")), "reason": str(exc)})
            continue
        client.registered.append(tool.name)
    client.ready = True
    _clients[server_id] = client
    return {
        "server": server_id,
        "status": "connected",
        "tools": list(client.registered),
        "skipped": skipped,
        "stderr_tail": list(client.stderr_tail),
        "url": str(getattr(client, "url", "") or ""),
    }


async def connect_by_id(cfg: dict, server_id: str, *, data_dir: str = "",
                        confirm=None) -> dict:
    key = (server_id or "").strip()
    spec = find_spec(cfg, key)
    try:
        result = await connect_server(spec, data_dir=data_dir, confirm=confirm)
    except BaseException as exc:
        _last_errors[key] = str(exc) or exc.__class__.__name__
        raise
    _last_errors.pop(key, None)
    return result


async def disconnect_server(server_id: str) -> bool:
    client = _clients.pop((server_id or "").strip(), None)
    if client is None:
        return False
    _last_errors.pop(client.server_id, None)
    unregister_mcp_server(client.server_id)
    client.registered.clear()
    await client.close()
    return True


def get_client(server_id: str) -> McpStdioClient | None:
    return _clients.get((server_id or "").strip())


async def close_all() -> int:
    servers = list(_clients)
    for server_id in servers:
        await disconnect_server(server_id)
    return len(servers)


def reset_approvals() -> None:
    _approvals.clear()


async def connect_from_config(cfg: dict, *, data_dir: str = "",
                              confirm=None) -> list[dict]:
    results: list[dict] = []
    for spec in (cfg or {}).get("mcp_servers") or []:
        if not isinstance(spec, dict) or not spec.get("enabled"):
            continue
        server_id = str(spec.get("id") or "").strip()
        try:
            results.append(
                await connect_by_id(cfg, server_id, data_dir=data_dir, confirm=confirm))
        except Exception as exc:
            results.append({
                "server": server_id or "?",
                "status": "error",
                "error": str(exc),
            })
    return results
