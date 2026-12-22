import asyncio
import os
from backend.memory.experience import is_experience_path, is_experience_skill_active
from backend.tools.base import Tool, ToolResult
from backend.core.context import (
    workspace_var, record_temp_file, request_external_access,
    is_path_granted, record_granted_dir, is_path_denied, cancel_event_var,
)

MAX_FILE_SIZE = 50 * 1024 * 1024
READ_TOKEN_LIMIT = 8000


def _estimate_tokens(content: str) -> int:
    """token 估算（与 apply_patch_tool 同口径）：utf-8 字节数 / 4。"""
    return len(content.encode("utf-8", errors="replace")) // 4


def set_workspace(path: str):
    workspace_var.set(os.path.abspath(path))
    os.makedirs(os.path.abspath(path), exist_ok=True)


def get_workspace() -> str | None:
    return workspace_var.get()


def _guard_prompt_target(full: str) -> ToolResult | None:
    """迭代 20（详细设计 11 §3.7）：prompts/ 目录写保护（落盘受限）。

    白名单内（backend/prompts/skills 非系统级 + backend/prompts/expertise）可写
    （优化会话中由「用户确认后实施」交互约束）；persona / 系统级 skill / templates 硬拒绝
    （Q1 拍板：系统级 skill 与 persona 禁止自动进化）。返回 None=放行，ToolResult=拒绝。
    """
    from backend.evolution.whitelist import is_prompt_path, validate_prompt_target

    try:
        if not is_prompt_path(full):
            return None
        if validate_prompt_target(full):
            return None
    except Exception:
        pass
    return ToolResult(
        success=False,
        message=(
            "拒绝写入 prompts/ 目录：该路径不在系统优化白名单内"
            "（仅 backend/prompts/skills 非系统级 skill 与 backend/prompts/expertise 可写；"
            "persona / 系统级 skill / templates 受保护，禁止自动修改）。如确需修改请人工编辑。"
        ),
    )


def _resolve_path(path: str) -> str | None:
    ws = workspace_var.get()
    if not ws:
        return None
    full = os.path.abspath(os.path.join(ws, path))
    
    return os.path.realpath(full)


def _is_within_workspace(full_path: str) -> bool:
    ws = workspace_var.get()
    if not ws:
        return False
    
    ws_real = os.path.realpath(ws)
    full_real = os.path.realpath(full_path)
    
    
    
    
    
    try:
        common = os.path.commonpath([full_real, ws_real])
    except ValueError:
        return False
    return common == ws_real


def _is_cancelled() -> bool:
    """检查当前请求是否被用户取消（停止生成）。供工具内长操作使用。"""
    ev = cancel_event_var.get()
    return ev is not None and ev.is_set()


async def _require_access(full_path: str, display_path: str, tool_name: str) -> ToolResult | None:
    """检查路径访问权限。通过返回 None，拒绝返回 ToolResult 错误。"""
    if is_experience_path(full_path) and is_experience_skill_active():
        return None
    if _is_within_workspace(full_path):
        return None
    
    if is_path_granted(full_path):
        return None
    
    if is_path_denied(full_path):
        return ToolResult(
            success=False,
            message=(
                f"访问被拒绝：路径 {display_path} 所在的目录之前已被用户拒绝授权。"
                f"请不要再尝试访问此目录或其子目录下的任何文件。"
            ),
        )
    allowed = await request_external_access(tool_name, display_path)
    if not allowed:
        from backend.core.context import subtask_authorization_var
        request = subtask_authorization_var.get()
        if request:
            return ToolResult(
                success=False,
                message="需要主模型取得用户授权后才能继续",
                data={"status": "blocked", "authorization_request": request},
            )
        return ToolResult(
            success=False,
            message=(
                f"用户拒绝了访问工作区外的路径: {display_path}。"
                f"请停止当前任务，不要再尝试访问此路径所在目录及其子目录下的任何文件。"
            ),
        )
    
    record_granted_dir(full_path)
    return None


class FileReadTool(Tool):
    name = "file_read"
    description = (
        "读取文件内容（精确读）。内部按 token 数（utf-8 字节/4）统计：≤8000 token 返回全文"
        "或指定行区间；超过 8000 token 本工具拒绝读取并返回错误——请先用 read_large_file"
        "（大文件阅读）获取索引与分页表，再按分页行区间用 file_read(path, start_line, end_line)"
        "精确读取所需片段。"
    )
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "文件路径（相对工作区或绝对路径）"},
            "start_line": {"type": "integer", "description": "可选：起始行号（1-based），配合 end_line 按行区间读取"},
            "end_line": {"type": "integer", "description": "可选：结束行号（含，1-based）"},
        },
        "required": ["path"],
    }

    async def execute(self, path: str, **kwargs) -> ToolResult:
        full = _resolve_path(path)
        if not full:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(full, path, self.name)
        if denied:
            return denied
        if not os.path.isfile(full):
            candidates = []
            parent = os.path.dirname(full)
            if parent and os.path.isdir(parent):
                prefix = os.path.splitext(os.path.basename(path))[0]
                try:
                    for f in sorted(os.listdir(parent)):
                        fp = os.path.join(parent, f)
                        if os.path.isfile(fp) and f.startswith(prefix):
                            candidates.append(f)
                except OSError:
                    pass
            msg = f"文件不存在: {path}"
            if candidates:
                msg += f"。相似文件: {', '.join(candidates[:10])}"
            return ToolResult(success=False, message=msg)
        size = os.path.getsize(full)
        if size > MAX_FILE_SIZE:
            return ToolResult(success=False, message=f"文件过大 ({size/1024/1024:.1f}MB)，上限 50MB")
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as f:
                content = f.read()
        except Exception as e:
            return ToolResult(success=False, message=f"读取失败: {e}")
        lines = content.splitlines()
        total = len(lines)

        try:
            import hashlib
            _mem = kwargs.get("__memory__")
            _conv = kwargs.get("__conv_id__")
            if _mem is not None and _conv:
                _mtime = os.path.getmtime(full)
                _hash = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()
                _mem.record_doc_file(_conv, os.path.normpath(full), _mtime, size, _hash)
        except Exception:
            pass

        from backend.core.context import config_var

        _rcfg = ((config_var.get() or {}).get("reading") or {})
        _max_strategy = int(_rcfg.get("max_strategy_chars") or 5000000)
        if len(content) > _max_strategy:
            return ToolResult(
                success=False,
                message=(
                    f"文件过大（{len(content)} 字符超过阅读管线上限 {_max_strategy}）："
                    f"file_read 拒绝读取。请使用 read_large_file（大文件阅读）获取索引与分页表，"
                    f"再按行区间精确读取所需片段。"
                ),
            )

        start_line = kwargs.get("start_line")
        end_line = kwargs.get("end_line")

        if start_line is not None or end_line is not None:
            try:
                s = max(1, int(start_line or 1))
                e = min(total, int(end_line or total))
            except (TypeError, ValueError):
                return ToolResult(success=False, message="start_line/end_line 必须是整数行号")
            if s > e:
                return ToolResult(success=False, message=f"start_line({s}) 大于 end_line({e})")
            seg = "\n".join(f"{i}: {line}" for i, line in enumerate(lines[s - 1:e], start=s))
            seg_tokens = _estimate_tokens(seg)
            if seg_tokens > READ_TOKEN_LIMIT:
                return ToolResult(
                    success=False,
                    message=(
                        f"该行区间过大（约 {seg_tokens} tokens，上限 {READ_TOKEN_LIMIT}）："
                        f"请缩小 start_line/end_line 区间（每段 ≤{READ_TOKEN_LIMIT} tokens）再读；"
                        f"若不确定关键内容位置，先用 read_large_file 获取分页表定位。"
                    ),
                )
            info = f"文件大小: {size/1024:.1f}KB | 总行数: {total} | 已读行 {s}-{e}（共 {e - s + 1} 行）"
            return ToolResult(success=True, data={"content": seg, "size": size, "info": info})

        whole_tokens = _estimate_tokens(content)
        if whole_tokens > READ_TOKEN_LIMIT:
            return ToolResult(
                success=False,
                message=(
                    f"文件过大（约 {whole_tokens} tokens，上限 {READ_TOKEN_LIMIT}）："
                    f"file_read 拒绝整读。请先用 read_large_file（大文件阅读）获取索引与分页表，"
                    f"再按分页行区间用 file_read(path, start_line, end_line) 精确读取所需片段。"
                ),
            )
        info = f"文件大小: {size/1024:.1f}KB | 字符数: {len(content)} | tokens: {whole_tokens}"
        return ToolResult(success=True, data={"content": content, "size": size, "info": info})


class FileListTool(Tool):
    name = "file_list"
    description = "列出目录下的文件和子目录（一级，不递归）。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目录路径，默认为工作区根目录"},
        },
        "required": [],
    }

    async def execute(self, path: str = "", **kwargs) -> ToolResult:
        ws = workspace_var.get()
        full = _resolve_path(path) if path else ws
        if not full:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(full, path or "/", self.name)
        if denied:
            return denied
        if not os.path.isdir(full):
            return ToolResult(success=False, message=f"目录不存在: {path or '/'}")
        try:
            entries = os.listdir(full)
            items = []
            for name in sorted(entries):
                fp = os.path.join(full, name)
                items.append({"name": name, "type": "dir" if os.path.isdir(fp) else "file", "size": os.path.getsize(fp) if os.path.isfile(fp) else 0})
            return ToolResult(success=True, data={"items": items, "path": path or "/"})
        except Exception as e:
            return ToolResult(success=False, message=f"列表失败: {e}")


class FileTreeTool(Tool):
    name = "file_tree"
    description = "递归列出目录树（默认深度 3 层）。"
    parameters = {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "目录路径"},
            "max_depth": {"type": "integer", "description": "最大递归深度，默认 3"},
        },
        "required": [],
    }

    async def execute(self, path: str = "", max_depth: int = 3, **kwargs) -> ToolResult:
        ws = workspace_var.get()
        full = _resolve_path(path) if path else ws
        if not full:
            return ToolResult(success=False, message="工作区未设置")
        denied = await _require_access(full, path or "/", self.name)
        if denied:
            return denied
        if not os.path.isdir(full):
            return ToolResult(success=False, message=f"目录不存在: {path or '/'}")
        try:
            lines = []
            
            await asyncio.to_thread(self._build_tree, full, "", lines, max_depth)
            return ToolResult(success=True, data={"tree": "\n".join(lines)})
        except Exception as e:
            return ToolResult(success=False, message=f"树形列表失败: {e}")

    def _build_tree(self, dir_path: str, prefix: str, lines: list, max_depth: int, depth: int = 0):
        if depth > max_depth:
            lines.append(f"{prefix}└── ...")
            return
        try:
            entries = sorted(os.listdir(dir_path))
        except PermissionError:
            lines.append(f"{prefix}└── (无权限)")
            return
        for i, name in enumerate(entries):
            if name.startswith(".") and depth == 0:
                continue
            fp = os.path.join(dir_path, name)
            is_last = i == len(entries) - 1
            connector = "└── " if is_last else "├── "
            lines.append(f"{prefix}{connector}{name}")
            if os.path.isdir(fp):
                extension = "    " if is_last else "│   "
                self._build_tree(fp, prefix + extension, lines, max_depth, depth + 1)
