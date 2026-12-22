"""orchestration/orphan_procs.py — command 子进程登记与孤儿清理。

执行期间把子进程 pid 登记到 <data_dir>/run/command_procs.jsonl；后端启动时按登记
逐条核对「进程是否存在 + 命令行是否匹配登记命令 + 登记者是否仍存活」，命中才定点
终止。只认精确 PID，不做按映像名/过滤器的批量终止。
"""

import asyncio
import json
import logging
import os
import re
import sys
import time

logger = logging.getLogger(__name__)

_REG_NAME = "command_procs.jsonl"
MCP_REG_NAME = "mcp_procs.jsonl"
_LOCK = asyncio.Lock()
_MIN_MATCH_LEN = 8


def registry_path(data_dir: str, name: str = "") -> str:
    return os.path.join(data_dir, "run", name or _REG_NAME) if data_dir else ""


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().lower()


def _norm_loose(text: str) -> str:
    return _norm(text).replace('"', "").replace("'", "")


def _read(data_dir: str, name: str = "") -> list[dict]:
    path = registry_path(data_dir, name)
    if not path:
        return []
    entries: list[dict] = []
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if isinstance(item, dict) and item.get("pid"):
                    entries.append(item)
    except OSError:
        return []
    return entries


def _write(data_dir: str, entries: list[dict], name: str = "") -> None:
    path = registry_path(data_dir, name)
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = f"{path}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            for item in entries:
                f.write(json.dumps(item, ensure_ascii=False) + "\n")
        os.replace(tmp, path)
    except OSError as e:
        logger.debug("orphan_procs: 写登记表失败: %s", e)


async def register_command_proc(data_dir: str, pid: int, conv_id: str, command: str,
                                tool_call_id: str = "", *, name: str = "") -> None:
    if not data_dir or not pid:
        return
    async with _LOCK:
        entries = _read(data_dir, name)
        entries.append({
            "pid": int(pid),
            "owner_pid": os.getpid(),
            "conv_id": conv_id or "",
            "command": command or "",
            "tool_call_id": tool_call_id or "",
            "started_at": time.time(),
        })
        _write(data_dir, entries, name)


async def unregister_command_proc(data_dir: str, pid: int, *, name: str = "") -> None:
    if not data_dir or not pid:
        return
    async with _LOCK:
        entries = _read(data_dir, name)
        kept = [e for e in entries if int(e.get("pid") or 0) != int(pid)]
        if len(kept) != len(entries):
            _write(data_dir, kept, name)


def _match_command(actual_cmd: str, registered_cmd: str, *, loose: bool = False) -> bool:
    want = (_norm_loose if loose else _norm)(registered_cmd)
    if len(want) < _MIN_MATCH_LEN:
        return False
    return want in (_norm_loose if loose else _norm)(actual_cmd)


async def _query_processes(pids: list[int]) -> dict[int, dict] | None:
    if not pids:
        return {}
    if sys.platform == "win32":
        cond = " or ".join(f"ProcessId={int(p)}" for p in pids)
        script = (
            f'Get-CimInstance Win32_Process -Filter "{cond}" | '
            'ForEach-Object { [PSCustomObject]@{ pid = $_.ProcessId; name = $_.Name; '
            'cmd = $_.CommandLine } } | ConvertTo-Json -Compress'
        )
        argv = ["powershell", "-NoProfile", "-NonInteractive", "-Command", script]
    else:
        argv = ["/bin/sh", "-c", "ps -o pid=,comm=,args= -p " + ",".join(str(int(p)) for p in pids)]
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv, stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=15)
    except (OSError, asyncio.TimeoutError) as e:
        logger.debug("orphan_procs: 进程查询失败: %s", e)
        return None
    text = (out or b"").decode("utf-8", errors="replace").strip()
    infos: dict[int, dict] = {}
    if sys.platform == "win32":
        if not text:
            return {}
        try:
            data = json.loads(text)
        except ValueError:
            logger.debug("orphan_procs: 进程查询输出无法解析")
            return None
        if isinstance(data, dict):
            data = [data]
        for item in data:
            if not isinstance(item, dict):
                continue
            try:
                pid = int(item.get("pid"))
            except (TypeError, ValueError):
                continue
            infos[pid] = {"name": item.get("name") or "", "cmd": item.get("cmd") or ""}
        return infos
    for line in text.splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) >= 3:
            try:
                infos[int(parts[0])] = {"name": parts[1], "cmd": parts[2]}
            except ValueError:
                continue
    return infos


async def _kill_pid(pid: int) -> bool:
    try:
        if sys.platform == "win32":
            proc = await asyncio.create_subprocess_exec(
                "taskkill", "/pid", str(int(pid)), "/T", "/F",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        else:
            proc = await asyncio.create_subprocess_exec(
                "kill", "-9", str(int(pid)),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
        await asyncio.wait_for(proc.wait(), timeout=10)
        return proc.returncode == 0
    except (OSError, asyncio.TimeoutError) as e:
        logger.debug("orphan_procs: 终止 pid=%s 失败: %s", pid, e)
        return False


async def cleanup_orphans(data_dir: str, *, name: str = "", loose_match: bool = False) -> dict:
    entries = _read(data_dir, name)
    report: dict = {"checked": len(entries), "killed": [], "skipped": []}
    if not entries:
        return report
    query: set[int] = set()
    for item in entries:
        for key in ("pid", "owner_pid"):
            try:
                value = int(item.get(key) or 0)
            except (TypeError, ValueError):
                value = 0
            if value > 0:
                query.add(value)
    infos = await _query_processes(sorted(query))
    if infos is None:
        logger.warning("orphan_procs: 无法查询进程，保留登记表待下次启动清理")
        return report
    self_pids = {os.getpid()}
    try:
        self_pids.add(os.getppid())
    except (AttributeError, OSError):
        pass
    async with _LOCK:
        kept: list[dict] = []
        for item in entries:
            try:
                pid = int(item.get("pid"))
            except (TypeError, ValueError):
                continue
            info = infos.get(pid)
            if not info:
                report["skipped"].append({"pid": pid, "reason": "进程已退出"})
                continue
            if pid in self_pids:
                report["skipped"].append({"pid": pid, "reason": "当前进程树"})
                kept.append(item)
                continue
            try:
                owner = int(item.get("owner_pid") or 0)
            except (TypeError, ValueError):
                owner = 0
            if owner > 0 and owner not in self_pids and infos.get(owner):
                report["skipped"].append({"pid": pid, "reason": "登记者仍在运行"})
                kept.append(item)
                continue
            if not _match_command(info.get("cmd") or "", item.get("command") or "",
                                  loose=loose_match):
                report["skipped"].append({"pid": pid, "reason": "命令行不匹配，疑似 PID 复用"})
                continue
            if await _kill_pid(pid):
                report["killed"].append({"pid": pid, "command": (item.get("command") or "")[:120]})
            else:
                report["skipped"].append({"pid": pid, "reason": "终止失败"})
                kept.append(item)
        _write(data_dir, kept, name)
    return report
