import asyncio
import fnmatch
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

from backend.tools.base import Tool, ToolResult
from backend.tools.file_tools import _resolve_path, _is_within_workspace, _require_access, get_workspace, _is_cancelled
from backend.core.context import cancel_event_var

IGNORE_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv",
    ".idea", ".vscode", "dist", "build", "target", "out", ".next",
}

MAX_FILE_SIZE = 1 * 1024 * 1024
BINARY_CHECK_BYTES = 8192


def _is_binary(filepath: str) -> bool:
    try:
        with open(filepath, "rb") as f:
            chunk = f.read(BINARY_CHECK_BYTES)
            return b"\x00" in chunk
    except OSError:
        return True


def _scan_file(filepath, rel, regex, matches, limit, cancel_event):
    try:
        if os.path.getsize(filepath) > MAX_FILE_SIZE:
            return
    except OSError:
        return
    if _is_binary(filepath):
        return
    try:
        with open(filepath, "r", encoding="utf-8", errors="replace") as f:
            for lineno, line in enumerate(f, 1):
                if cancel_event is not None and cancel_event.is_set():
                    return
                if regex.search(line):
                    matches.append(f"{rel}:{lineno}: {line.rstrip()}")
                    if len(matches) >= limit:
                        return
    except OSError:
        return


def _grep_sync(search_target, pattern, include, limit, ws, cancel_event):
    """同步 grep 实现（S-3：放线程池执行，避免大目录扫描阻塞事件循环）。

    search_target 为目录时递归遍历，为单个文件时只搜该文件。
    cancel_event 为 asyncio.Event 对象（ContextVar 不跨线程，须显式传入），
    线程内检查 is_set() 实现协作取消（stop 时尽快退出并返回部分结果）。
    """
    if os.path.isdir(search_target):
        rg = _find_rg()
        if rg:
            matches = _grep_with_rg(rg, search_target, pattern, include, limit, ws, cancel_event)
            if matches is not None:
                return matches, None
    regex = re.compile(pattern)
    matches = []
    try:
        if os.path.isfile(search_target):
            rel = os.path.relpath(search_target, ws) if ws else search_target
            _scan_file(search_target, rel, regex, matches, limit, cancel_event)
            return matches, None
        for dirpath, dirnames, filenames in os.walk(search_target):
            if cancel_event is not None and cancel_event.is_set():
                break
            dirnames[:] = [d for d in dirnames if d not in IGNORE_DIRS]
            for filename in filenames:
                if cancel_event is not None and cancel_event.is_set():
                    break
                if include and not fnmatch.fnmatch(filename, include):
                    continue
                filepath = os.path.join(dirpath, filename)
                rel = os.path.relpath(filepath, ws) if ws else filepath
                _scan_file(filepath, rel, regex, matches, limit, cancel_event)
                if len(matches) >= limit:
                    break
            if len(matches) >= limit:
                break
    except OSError as e:
        return matches, f"搜索失败: {e}"
    return matches, None


def _find_rg():
    exe = "rg.exe" if os.name == "nt" else "rg"
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    bundled = os.path.join(root, "assets", exe)
    if os.path.isfile(bundled):
        return bundled
    return shutil.which("rg") or ""


def _grep_with_rg(rg, search_target, pattern, include, limit, ws, cancel_event):
    args = [rg, "--json", "--no-config", "--no-ignore", "--hidden",
            "--max-filesize", str(MAX_FILE_SIZE), "-e", pattern]
    if include:
        args += ["--glob", include]
    for d in sorted(IGNORE_DIRS):
        args += ["--glob", "!" + d]
    args.append(search_target)
    try:
        proc = subprocess.Popen(
            args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return None
    matches = []
    early = False
    try:
        for line in proc.stdout:
            if cancel_event is not None and cancel_event.is_set():
                early = True
                break
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if event.get("type") != "match":
                continue
            data = event.get("data") or {}
            path_text = (data.get("path") or {}).get("text")
            line_text = (data.get("lines") or {}).get("text")
            if path_text is None or line_text is None:
                continue
            rel = os.path.relpath(path_text, ws) if ws else path_text
            matches.append(f"{rel}:{data.get('line_number', 0)}: {line_text.rstrip()}")
            if len(matches) >= limit:
                early = True
                break
    finally:
        if proc.poll() is None:
            proc.kill()
        proc.wait()
    if early:
        return matches
    if proc.returncode not in (0, 1):
        return None
    return matches


class GrepTool(Tool):
    name = "grep"
    description = (
        "搜索文件内容（正则匹配）。path 可以是目录（递归搜索）或单个文件。"
        "返回文件路径、行号和匹配行内容。支持 include 参数过滤文件名（如 *.py）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "正则表达式，用于搜索文件内容",
            },
            "path": {
                "type": "string",
                "description": "搜索目录（相对工作区路径，递归搜索）或单个文件路径，默认为工作区根目录；path 为文件时忽略 include",
            },
            "include": {
                "type": "string",
                "description": "文件名匹配模式，如 *.py 或 *.{ts,tsx}",
            },
            "limit": {
                "type": "integer",
                "description": "最大返回条数，默认 100",
            },
        },
        "required": ["pattern"],
    }

    async def execute(
        self, pattern: str, path: str = "", include: str = "", limit: int = 100, **kwargs
    ) -> ToolResult:
        ws = get_workspace()
        target = _resolve_path(path) if path else ws
        if not target:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(target, path or "/", self.name)
        if denied:
            return denied
        if not os.path.exists(target):
            return ToolResult(success=False, message=f"路径不存在: {path or '/'}")
        if not os.path.isdir(target) and not os.path.isfile(target):
            return ToolResult(success=False, message=f"不是文件或目录: {path or '/'}")

        try:
            regex = re.compile(pattern)
        except re.error as e:
            return ToolResult(success=False, message=f"正则错误: {e}")

        matches = []
        
        cancel_event = cancel_event_var.get()
        matches, err = await asyncio.to_thread(_grep_sync, target, pattern, include, limit, ws, cancel_event)
        if err:
            return ToolResult(success=False, message=err)

        if not matches:
            return ToolResult(
                success=True,
                message=f"未找到匹配模式: {pattern}",
                data={"matches": [], "count": 0},
            )

        output = f"找到 {len(matches)} 条匹配:\n" + "\n".join(matches)

        if len(matches) >= limit:
            output += f"\n(已达到上限 {limit} 条，结果可能不完整)"

        if _is_cancelled():
            output += "\n(已中止：用户停止生成，仅包含中止前的部分结果)"

        return ToolResult(
            success=True,
            data={"matches": matches, "count": len(matches), "output": output, "cancelled": _is_cancelled()},
        )


class GlobTool(Tool):
    name = "glob"
    description = (
        "按 glob 模式匹配文件路径，如 **/*.py 或 src/**/*.ts。"
        "返回匹配的文件相对路径列表。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": "glob 匹配模式，如 **/*.py",
            },
            "path": {
                "type": "string",
                "description": "搜索目录（相对工作区路径），默认为工作区根目录",
            },
            "limit": {
                "type": "integer",
                "description": "最大返回条数，默认 200",
            },
        },
        "required": ["pattern"],
    }

    async def execute(
        self, pattern: str, path: str = "", limit: int = 200, **kwargs
    ) -> ToolResult:
        ws = get_workspace()
        root = _resolve_path(path) if path else ws
        if not root:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(root, path or "/", self.name)
        if denied:
            return denied
        if not os.path.isdir(root):
            return ToolResult(success=False, message=f"目录不存在: {path or '/'}")
        try:
            recursive = "**" in pattern
            
            if recursive:
                paths = await asyncio.to_thread(lambda: list(Path(root).rglob(pattern)))
            else:
                paths = await asyncio.to_thread(lambda: list(Path(root).glob(pattern)))
        except Exception as e:
            return ToolResult(success=False, message=f"glob 匹配错误: {e}")

        results = []
        for p in paths:
            if results and len(results) >= limit:
                break
            if _is_cancelled():
                break
            if p.is_file():
                results.append(os.path.relpath(str(p), root))

        if not results:
            return ToolResult(
                success=True,
                message=f"未找到匹配模式 {pattern} 的文件",
                data={"files": [], "count": 0},
            )

        output = f"找到 {len(results)} 个文件:\n" + "\n".join(results)
        if len(results) >= limit:
            output += f"\n(已达到上限 {limit} 条，结果可能不完整)"
        if _is_cancelled():
            output += "\n(已中止：用户停止生成，仅包含中止前的部分结果)"

        return ToolResult(
            success=True,
            data={"files": results, "count": len(results), "output": output, "cancelled": _is_cancelled()},
        )
