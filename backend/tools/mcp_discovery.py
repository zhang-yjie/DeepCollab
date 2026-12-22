import asyncio
import logging
import re
import subprocess
import sys

import httpx

from backend.tools.mcp_http import (
    CLIENT_INFO,
    PROTOCOL_VERSION,
    SSE_PATH,
    STREAM_PATH,
    LegacySseSession,
    parse_response_body,
)

logger = logging.getLogger(__name__)

PROBE_TIMEOUT_S = 1.5
SSE_PROBE_TIMEOUT_S = 2.5
PROBE_CONCURRENCY = 32
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "0.0.0.0", "::1", "::"})
_ADDR = re.compile(r"^(?:\[(?P<v6>[^\]]*)\]|(?P<v4>[^:]*)):(?P<port>\d+)$")


def parse_listening_ports(text: str) -> list[int]:
    ports: set[int] = set()
    for line in (text or "").splitlines():
        if "LISTEN" not in line.upper():
            continue
        for field in line.split():
            match = _ADDR.match(field.strip())
            if not match:
                continue
            host = (match.group("v6") or match.group("v4") or "").strip()
            if host not in LOOPBACK_HOSTS:
                break
            try:
                port = int(match.group("port"))
            except ValueError:
                break
            if 0 < port < 65536:
                ports.add(port)
            break
    return sorted(ports)


def _netstat_text() -> str:
    commands = (
        [["netstat", "-ano"]]
        if sys.platform == "win32"
        else [["ss", "-ltn"], ["netstat", "-ltn"]]
    )
    for command in commands:
        try:
            proc = subprocess.run(
                command, capture_output=True, text=True,
                timeout=20, errors="replace")
        except (OSError, subprocess.SubprocessError):
            continue
        if proc.stdout:
            return proc.stdout
    return ""


def list_listening_ports() -> list[int]:
    return parse_listening_ports(_netstat_text())


def _initialize_payload() -> dict:
    return {
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        },
    }


def _server_info(msg) -> dict | None:
    result = msg.get("result") if isinstance(msg, dict) else None
    info = result.get("serverInfo") if isinstance(result, dict) else None
    if not isinstance(info, dict):
        return None
    name = str(info.get("name") or "").strip()
    if not name:
        return None
    return {"name": name, "version": str(info.get("version") or "")}


async def _probe_stream(client: httpx.AsyncClient, url: str) -> dict | None:
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    try:
        resp = await client.post(
            url, headers=headers, json=_initialize_payload(),
            timeout=PROBE_TIMEOUT_S)
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    session_id = resp.headers.get("mcp-session-id")
    info = _server_info(parse_response_body(
        resp.status_code, resp.headers.get("content-type", ""), resp.text))
    if info is None:
        return None
    if session_id:
        try:
            await client.request(
                "DELETE", url, timeout=PROBE_TIMEOUT_S,
                headers={**headers, "mcp-session-id": session_id})
        except Exception:
            pass
    return info


async def _probe_sse(client: httpx.AsyncClient, url: str) -> dict | None:
    session = LegacySseSession(client, url, PROBE_TIMEOUT_S)
    try:
        await session.start(SSE_PROBE_TIMEOUT_S)
        msg = await session.request(_initialize_payload(), PROBE_TIMEOUT_S)
    except Exception:
        return None
    finally:
        try:
            await session.close()
        except Exception:
            pass
    return _server_info(msg)


async def discover_servers(ports: list[int] | None = None) -> list[dict]:
    targets = ports if ports is not None else list_listening_ports()
    if not targets:
        return []
    semaphore = asyncio.Semaphore(PROBE_CONCURRENCY)
    httpx_logger = logging.getLogger("httpx")
    previous_level = httpx_logger.level
    httpx_logger.setLevel(logging.WARNING)
    servers: list[dict] = []
    try:
        async with httpx.AsyncClient(follow_redirects=False) as client:
            async def run(url: str, probe):
                async with semaphore:
                    return await probe(client, url)

            streamed = await asyncio.gather(
                *(run(f"http://127.0.0.1:{port}{STREAM_PATH}", _probe_stream)
                  for port in targets),
                return_exceptions=True)
            missing: list[int] = []
            for port, item in zip(targets, streamed):
                if isinstance(item, dict):
                    servers.append({
                        "url": f"http://127.0.0.1:{port}{STREAM_PATH}",
                        "port": port, "transport": "stream", **item})
                    continue
                if isinstance(item, Exception):
                    logger.debug("MCP 端口探测异常: %s", item)
                missing.append(port)
            if missing:
                ssed = await asyncio.gather(
                    *(run(f"http://127.0.0.1:{port}{SSE_PATH}", _probe_sse)
                      for port in missing),
                    return_exceptions=True)
                for port, item in zip(missing, ssed):
                    if isinstance(item, dict):
                        servers.append({
                            "url": f"http://127.0.0.1:{port}{SSE_PATH}",
                            "port": port, "transport": "sse", **item})
                    elif isinstance(item, Exception):
                        logger.debug("MCP SSE 端口探测异常: %s", item)
    finally:
        httpx_logger.setLevel(previous_level)
    servers.sort(key=lambda item: item["port"])
    return servers
