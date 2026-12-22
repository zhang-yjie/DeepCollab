"""tools/code_nav_tools.py — 文件导航工具壳（outline / symbol_detail / read_lines / project_index）。

详细设计 docs/file-navigation-design.md。纯逻辑在 backend/code_nav.py（规避 tools 包
循环导入）；本模块只做：参数校验、路径安全（复用 file_tools._resolve_path/_require_access）、
预算入账（单次截断 + 累计上限）、结果组装。
"""

import datetime
import json
import os

from backend import code_nav
from backend.config import get_data_dir
from backend.tools.base import Tool, ToolResult
from backend.tools.file_tools import _resolve_path, _require_access


def _err(code: str, message: str = "", retryable: bool = False, details: dict | None = None) -> ToolResult:
    return ToolResult(success=False, message=json.dumps(
        code_nav.make_error(code, message, retryable, details), ensure_ascii=False))


def _config(kwargs: dict) -> dict:
    return kwargs.get("__config__") or {}


def _conv(kwargs: dict) -> str:
    return kwargs.get("__conv_id__") or ""


def _single_limit(config: dict) -> int:
    try:
        return int(((config.get("nav") or {}).get("budget") or {}).get("single_tokens") or 8000)
    except (TypeError, ValueError):
        return 8000


def _max_symbols(config: dict) -> int:
    try:
        return int(((config.get("nav") or {}).get("extractor") or {}).get("max_symbols") or 5000)
    except (TypeError, ValueError):
        return 5000


def _load(full: str, config: dict) -> tuple[list[str] | None, str | None, ToolResult | None]:
    lines, lang, err = code_nav.load_file_lines(full, config)
    if err:
        return None, None, _err(err["code"], err["message"], err.get("retryable", False), err.get("details") or {})
    return lines, lang, None


def _cut(raw: list[tuple[int, str]], limit: int) -> tuple[str, bool, int, int]:
    """按 token 预算截断（含行号前缀估算）。返回 (文本, truncated, next_start_line, 实际末行)。"""
    used = 0
    keep: list[tuple[int, str]] = []
    for no, text in raw:
        t = code_nav.estimate_tokens(f"{no}: {text}")
        if keep and used + t > limit:
            break
        used += t
        keep.append((no, text))
    truncated = len(keep) < len(raw)
    last_no = keep[-1][0] if keep else (raw[0][0] - 1 if raw else 0)
    next_start = last_no + 1 if truncated else 0
    body = "\n".join(f"{no}: {text}" for no, text in keep)
    return body, truncated, next_start, last_no


def _budget_view(conv: str, config: dict, tokens: int, single_limit: int) -> dict:
    return {
        "used_tokens": tokens,
        "single_limit": single_limit,
        "cumulative_used": code_nav.nav_usage(conv) if conv else 0,
        "cumulative_limit": code_nav.nav_limit(conv, config) if conv else 0,
    }


class OutlineTool(Tool):
    name = "outline"
    description = (
        "文件符号索引（免费，不计预算）：列出文件内的函数/方法/类/结构体/接口/枚举等符号清单"
        "（名称、类型、行号区间、置信度、定义行摘录），支持 offset/limit 分页。"
        "先看结构再按需下钻：符号详情用 symbol_detail，原文片段用 read_lines。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "文件路径（相对工作区或绝对路径）"},
            "offset": {"type": "integer", "description": "符号序号偏移（0-based，默认 0）"},
            "limit": {"type": "integer", "description": "返回条数上限（默认 200，最大 500）"},
        },
        "required": ["file"],
    }

    async def execute(self, file: str = "", **kwargs) -> ToolResult:
        if not file or not str(file).strip():
            return _err("NAV_INTERNAL", "file 不能为空")
        full = _resolve_path(str(file))
        if not full:
            return _err("NAV_WS_UNSET")
        denied = await _require_access(full, str(file), self.name)
        if denied:
            return denied
        try:
            offset = max(0, int(kwargs.get("offset") or 0))
            limit = max(1, min(int(kwargs.get("limit") or 200), 500))
        except (TypeError, ValueError):
            return _err("NAV_INTERNAL", "offset/limit 必须是整数")
        cfg = _config(kwargs)
        lines, lang, err = _load(full, cfg)
        if err:
            return err
        symbols = code_nav.extract_symbols(lines, lang, _max_symbols(cfg))
        total = len(symbols)
        page = symbols[offset:offset + limit]
        return ToolResult(success=True, message=f"找到 {total} 个符号，返回 {len(page)} 条",
                          data={
                              "file": str(file), "language": lang, "total": total,
                              "offset": offset, "limit": limit, "has_more": offset + limit < total,
                              "symbols": page,
                          })


def _parse_symbol_ref(ref) -> tuple[str, str, list[int]] | None:
    if not isinstance(ref, dict):
        return None
    name = str(ref.get("name") or "")
    kind = str(ref.get("kind") or "")
    rng = ref.get("range")
    if not name or not kind or not isinstance(rng, (list, tuple)) or len(rng) != 2:
        return None
    try:
        return name, kind, [int(rng[0]), int(rng[1])]
    except (TypeError, ValueError):
        return None


class SymbolDetailTool(Tool):
    name = "symbol_detail"
    description = (
        "单符号详情（计入预算）：返回符号元数据 + 符号体原文（带行号）。"
        "symbol_ref 取 outline 返回的 {name, kind, range}。超过单次预算自动截断并给出 next_start_line 续读；"
        "累计预算耗尽返回 NAV_BUDGET_EXCEEDED（改用手动小步读取或搜索定位）。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "文件路径（相对工作区或绝对路径）"},
            "symbol_ref": {
                "type": "object",
                "description": "符号引用：{\"name\": str, \"kind\": str, \"range\": [start, end]}，来自 outline 返回值",
            },
        },
        "required": ["file", "symbol_ref"],
    }

    async def execute(self, file: str = "", symbol_ref: dict = None, **kwargs) -> ToolResult:
        if not file or not str(file).strip():
            return _err("NAV_INTERNAL", "file 不能为空")
        parsed = _parse_symbol_ref(symbol_ref)
        if not parsed:
            return _err("NAV_INTERNAL", "symbol_ref 必须是 {name, kind, range: [start, end]}")
        name, kind, rng = parsed
        full = _resolve_path(str(file))
        if not full:
            return _err("NAV_WS_UNSET")
        denied = await _require_access(full, str(file), self.name)
        if denied:
            return denied
        cfg = _config(kwargs)
        lines, lang, err = _load(full, cfg)
        if err:
            return err
        symbols = code_nav.extract_symbols(lines, lang, _max_symbols(cfg))
        matches = [s for s in symbols if s["name"] == name and s["kind"] == kind and s["range"][0] == rng[0]]
        if not matches:
            return _err("NAV_SYMBOL_NOT_FOUND", f"符号 {name}({kind})@行{rng[0]} 未找到（先 outline 确认）")
        sym = matches[0]
        if len(matches) > 1:
            same = [s for s in matches if s["range"] == rng]
            if same:
                sym = same[0]
            else:
                sym = dict(matches[0])
                sym["confidence"] = 0.5
        start, end = sym["range"]
        raw = [(i, lines[i - 1]) for i in range(start, min(end, len(lines)) + 1)]
        limit = _single_limit(cfg)
        body, truncated, next_start, last_no = _cut(raw, limit)
        tokens = code_nav.estimate_tokens(body)
        conv = _conv(kwargs)
        if conv and not code_nav.nav_can_charge(conv, tokens, cfg):
            return _err("NAV_BUDGET_EXCEEDED",
                        f"本会话导航阅读累计预算已耗尽（已用 {code_nav.nav_usage(conv)} token，"
                        f"上限 {code_nav.nav_limit(conv, cfg)}）。请改用 outline/grep 定位或 file_read 小步读取。")
        if conv:
            code_nav.nav_charge(conv, tokens)
        return ToolResult(success=True, data={
            "file": str(file), "language": lang, "symbol": sym, "content": body,
            "truncated": truncated,
            "next_start_line": next_start if truncated else None,
            "budget": _budget_view(conv, cfg, tokens, limit),
        })


class ReadLinesTool(Tool):
    name = "read_lines"
    description = (
        "原文行区间读取（计入预算）：按行号读取文件片段，带行号前缀，1-based 闭区间（end 可大于总行数则截断到末行）。"
        "超过单次预算自动截断并给出 next_start_line 续读；累计预算耗尽返回 NAV_BUDGET_EXCEEDED。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "file": {"type": "string", "description": "文件路径（相对工作区或绝对路径）"},
            "start_line": {"type": "integer", "description": "起始行号（1-based，必填）"},
            "end_line": {"type": "integer", "description": "结束行号（含端点，可大于总行数则截断到末行）"},
        },
        "required": ["file", "start_line", "end_line"],
    }

    async def execute(self, file: str = "", start_line: int = None, end_line: int = None, **kwargs) -> ToolResult:
        if not file or not str(file).strip():
            return _err("NAV_INTERNAL", "file 不能为空")
        try:
            s = int(start_line if start_line is not None else 0)
            e = int(end_line if end_line is not None else 0)
        except (TypeError, ValueError):
            return _err("NAV_BAD_RANGE", "start_line/end_line 必须是整数")
        if s < 1 or e < s:
            return _err("NAV_BAD_RANGE", f"行区间非法: start_line={s}, end_line={e}（1-based 且 start <= end）")
        full = _resolve_path(str(file))
        if not full:
            return _err("NAV_WS_UNSET")
        denied = await _require_access(full, str(file), self.name)
        if denied:
            return denied
        cfg = _config(kwargs)
        lines, lang, err = _load(full, cfg)
        if err:
            return err
        total = len(lines)
        e = min(e, total)
        raw = [(i, lines[i - 1]) for i in range(s, e + 1)]
        limit = _single_limit(cfg)
        body, truncated, next_start, last_no = _cut(raw, limit)
        tokens = code_nav.estimate_tokens(body)
        conv = _conv(kwargs)
        if conv and not code_nav.nav_can_charge(conv, tokens, cfg):
            return _err("NAV_BUDGET_EXCEEDED",
                        f"本会话导航阅读累计预算已耗尽（已用 {code_nav.nav_usage(conv)} token，"
                        f"上限 {code_nav.nav_limit(conv, cfg)}）。请改用 outline/grep 定位或 file_read 小步读取。")
        if conv:
            code_nav.nav_charge(conv, tokens)
        return ToolResult(success=True, data={
            "file": str(file), "language": lang, "total_lines": total,
            "start_line": s, "end_line": last_no,
            "truncated": truncated,
            "next_start_line": next_start if truncated else None,
            "budget": _budget_view(conv, cfg, tokens, limit),
            "lines": body,
        })


class ProjectIndexTool(Tool):
    name = "project_index"
    description = (
        "项目级轻量目录（免费，不计预算）：文件清单 + 每文件符号数/行数（不展开符号明细），"
        "展开某文件用 outline。递归遍历默认排除 .git/node_modules/.venv/__pycache__/dist/build 等目录。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "dir": {"type": "string", "description": "目录路径（相对工作区或绝对路径，默认工作区根）"},
        },
        "required": [],
    }

    async def execute(self, dir: str = "", **kwargs) -> ToolResult:
        from backend.core.context import workspace_var

        if dir and str(dir).strip():
            full = _resolve_path(str(dir))
            display = str(dir)
        else:
            full = workspace_var.get()
            display = ""
        if not full:
            return _err("NAV_WS_UNSET")
        denied = await _require_access(full, display or "/", self.name)
        if denied:
            return denied
        if not os.path.isdir(full):
            return _err("NAV_NOT_FOUND", f"目录不存在: {display or '/'}")
        cfg = _config(kwargs)
        cache_path = os.path.join(get_data_dir(), "memory", "nav_index.json")
        try:
            idx = code_nav.build_project_index(full, cfg, cache_path)
        except Exception as e:
            return _err("NAV_INTERNAL", f"项目索引构建失败: {e}")
        return ToolResult(success=True,
                          message=f"索引 {idx['total_files']} 个文件 / {idx['total_symbols']} 个符号，"
                                  f"跳过 {len(idx['skipped'])} 个",
                          data={
                              "dir": display, "total_files": idx["total_files"],
                              "total_symbols": idx["total_symbols"],
                              "files": idx["files"], "skipped": idx["skipped"],
                              "ts": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                          })
