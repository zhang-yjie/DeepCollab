"""backend/code_nav.py — 文件导航纯逻辑模块（详细设计 docs/file-navigation-design.md）。

与 tools/code_nav_tools.py 分离：工具壳在 tools/ 包（规避循环导入），
本模块只做纯逻辑——多语言符号提取器（行级扫描 + 括号/缩进配平）、
token 估算、预算记账（进程内）、项目索引快照（原子写）。
"""

import json
import os
import re
from dataclasses import dataclass, field, asdict


# ---------------------------------------------------------------- 常量与错误码

NAV_ERRORS = {
    "NAV_WS_UNSET": "工作区未设置",
    "NAV_ACCESS_DENIED": "路径访问被拒绝",
    "NAV_NOT_FOUND": "文件不存在",
    "NAV_TOO_LARGE": "文件超过导航提取上限",
    "NAV_BINARY": "检测到二进制/图片文件",
    "NAV_BAD_RANGE": "行区间非法",
    "NAV_TOO_MANY_SYMBOLS": "符号数超过单文件上限",
    "NAV_BUDGET_EXCEEDED": "本会话导航阅读累计预算已耗尽",
    "NAV_SYMBOL_NOT_FOUND": "符号未找到",
    "NAV_INTERNAL": "内部错误",
}

LANGUAGES = {
    ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "typescript",
    ".go": "go", ".rs": "rust", ".java": "java",
}

EXCLUDE_DIRS = {".git", "node_modules", ".venv", "__pycache__", "dist", "build",
                ".trash", ".superguy", "checkpoints"}

_BINARY_MAGICS = (
    (b"\x89PNG\r\n\x1a\n", "PNG"), (b"\xff\xd8\xff", "JPEG"), (b"GIF87a", "GIF"),
    (b"GIF89a", "GIF"), (b"BM", "BMP"), (b"\x00\x00\x01\x00", "ICO"),
    (b"II*\x00", "TIFF"), (b"MM\x00*", "TIFF"), (b"%PDF", "PDF"),
)


def make_error(code: str, message: str = "", retryable: bool = False, details: dict | None = None) -> dict:
    return {"code": code, "message": message or NAV_ERRORS.get(code, code),
            "retryable": retryable, "details": details or {}}


def language_for_path(path: str) -> str | None:
    ext = os.path.splitext(path)[1].lower()
    return LANGUAGES.get(ext)


def estimate_tokens(text: str) -> int:
    """4 字符 ≈ 1 token 的粗略估算（规格文档 §5）。"""
    return max(1, len(text) // 4)


def is_binary_head(head: bytes) -> str:
    if len(head) >= 12 and head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "WEBP"
    for magic, name in _BINARY_MAGICS:
        if head.startswith(magic):
            return name
    return ""


# ---------------------------------------------------------------- 行扫描状态机

class _LineState:
    """跨行扫描状态：字符串/注释跟踪，供大括号配平与 Python 续行判断。"""

    __slots__ = ("in_block_comment",)

    def __init__(self):
        self.in_block_comment = False


def _scan_line(line: str, state: _LineState) -> tuple[int, int]:
    """扫描一行：返回 (本行花括号差值, 本行括号增量)。跳过字符串与注释内容。

    字符串类型：双引号/单引号/反引号（含转义）；注释：// 行注释、/* */ 块注释。
    JS 正则字面量（/.../）未特殊处理（v1 已知简化，接受误计风险）。
    """
    braces = 0
    parens = 0
    i, n = 0, len(line)
    in_str = None  # '"' | "'" | "`"
    while i < n:
        c = line[i]
        if state.in_block_comment:
            if c == "*" and i + 1 < n and line[i + 1] == "/":
                state.in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_str:
            if c == "\\":
                i += 2
                continue
            if c == in_str:
                in_str = None
            i += 1
            continue
        if c in "\"'`":
            in_str = c
            i += 1
            continue
        if c == "/" and i + 1 < n and line[i + 1] == "/":
            break  # 行注释：行内剩余全部忽略
        if c == "/" and i + 1 < n and line[i + 1] == "*":
            state.in_block_comment = True
            i += 2
            continue
        if c == "{":
            braces += 1
        elif c == "}":
            braces -= 1
        elif c in "([":
            parens += 1
        elif c in ")]":
            parens -= 1
        i += 1
    return braces, parens


def _find_block_end(lines: list[str], start_idx: int) -> tuple[int, bool]:
    """从 start_idx 起配平 {}，返回 (闭合行索引, 是否正常闭合)（闭区间）。

    先找第一个 `{` 才开始计数（定义行可能换行后才出现 `{`）；
    找不到 `{` 视为单行符号（如表达式体箭头函数）返回 start_idx；
    配平到 EOF 未闭合返回末行（confidence 由调用方降级）。
    """
    state = _LineState()
    total = len(lines)
    depth = 0
    started = False
    for idx in range(start_idx, total):
        bal, _ = _scan_line(lines[idx], state)
        if not started:
            if bal > 0:
                started = True
                depth = bal
            continue
        depth += bal
        if depth <= 0:
            return idx, True
    return (start_idx if not started else total - 1), started


def _find_python_block_end(lines: list[str], start_idx: int, indent: int) -> tuple[int, bool]:
    """Python 缩进配平：返回 (函数/类体结束行索引, 是否正常闭合)（闭区间）。

    定义行括号未闭合（多行签名）时先跳过续行；括号刚闭合的那一行也跳过
    （闭合行缩进可能为 0，不应参与缩进判断）；之后按缩进 <= 定义行缩进判定结束。
    """
    total = len(lines)
    state = _LineState()
    paren = 0
    was_open = False
    for idx in range(start_idx, total):
        raw = lines[idx]
        if not raw.strip() or raw.strip().startswith("#"):
            continue
        if raw.strip().endswith("\\"):
            continue
        _, pd = _scan_line(raw, state)
        paren += pd
        if paren > 0:
            was_open = True
            continue
        if was_open:
            was_open = False
            continue  # 括号刚闭合的行本身跳过
        if idx == start_idx:
            continue  # 定义行自身（如 `def f():`）
        cur_indent = len(raw) - len(raw.lstrip(" \t"))
        if cur_indent <= indent:
            return idx - 1, True
    return total - 1, False


def _python_body_end(raw: str, lines: list[str], start_idx: int, indent: int) -> tuple[int, bool]:
    """Python 定义行体边界：单行体（`def f(): return 1`）end = 定义行；否则缩进配平。"""
    m = re.search(r"\)[^:#]*:", raw)
    if m and raw[m.end():].strip() and not raw[m.end():].strip().startswith("#"):
        return start_idx, True
    return _find_python_block_end(lines, start_idx, indent)


# ---------------------------------------------------------------- 定义行匹配

_PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+(\w+)")
_PY_CLASS = re.compile(r"^\s*class\s+(\w+)")
_JS_FUNC = re.compile(r"^\s*(?:export\s+)?(?:async\s+)?function\s*\*?\s*(\w+)(?:<[^>]*>)?\s*\(")
_JS_CLASS = re.compile(r"^\s*(?:export\s+)?class\s+(\w+)")
_JS_INTERFACE = re.compile(r"^\s*(?:export\s+)?interface\s+(\w+)")
_JS_ENUM = re.compile(r"^\s*(?:export\s+)?enum\s+(\w+)")
_JS_ARROW = re.compile(r"^\s*(?:export\s+)?(?:const|let|var)\s+(\w+)\s*=\s*(?:async\s*)?\([^)]*\)\s*=>")
_JS_METHOD = re.compile(
    r"^\s+(?:async\s+)?(?:static\s+)?\*?\s*(?:get\s+|set\s+)?"
    r"(?!if\b|for\b|while\b|switch\b|catch\b|return\b|new\b|delete\b|typeof\b|instanceof\b|in\b|of\b)"
    r"\w+\s*\([^)]*\)[^{]*\{"
)
_GO_FUNC = re.compile(r"^\s*func\s+(\w+)(?:\[[^\]]*\])?\s*\(")
_GO_METHOD = re.compile(r"^\s*func\s*\([^)]*\)\s*(\w+)(?:\[[^\]]*\])?\s*\(")
_GO_STRUCT = re.compile(r"^\s*type\s+(\w+)(?:\[[^\]]*\])?\s+struct\b")
_GO_INTERFACE = re.compile(r"^\s*type\s+(\w+)(?:\[[^\]]*\])?\s+interface\b")
_RS_FN = re.compile(r"^\s*(?:pub\s+)?(?:async\s+)?fn\s+(\w+)")
_RS_STRUCT = re.compile(r"^\s*(?:pub\s+)?struct\s+(\w+)")
_RS_ENUM = re.compile(r"^\s*(?:pub\s+)?enum\s+(\w+)")
_RS_TRAIT = re.compile(r"^\s*(?:pub\s+)?trait\s+(\w+)")
_RS_IMPL = re.compile(r"^\s*(?:pub\s+)?impl\b")
_JAVA_TYPE = re.compile(r"^\s*(?:(?:public|private|protected)\s+)?(?:static\s+)?(?:final\s+)?(?:abstract\s+)?(class|interface|enum)\s+(\w+)")
_JAVA_METHOD = re.compile(
    r"^\s+(?:(?:public|private|protected)\s+)?(?:static\s+)?(?:final\s+)?(?:synchronized\s+)?"
    r"[\w<>,\[\]\s]+?\([^)]*\)\s*(?:\{|throws\b)"
)
_JAVA_STOPWORDS = {
    "if", "for", "while", "switch", "catch", "return", "new", "throw",
    "else", "do", "try", "finally", "case", "default", "assert", "synchronized",
}


@dataclass
class Symbol:
    name: str
    kind: str
    start: int
    end: int
    confidence: float = 1.0
    skeleton: str = ""
    deps: list = field(default_factory=list)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["range"] = [d.pop("start"), d.pop("end")]
        return d


def extract_symbols(lines: list[str], language: str, max_symbols: int = 5000) -> list[dict]:
    """多语言符号提取（v1 行级扫描 + 配平）。返回按起始行排序的符号 dict 列表。"""
    symbols: list[Symbol] = []
    containers: list[tuple[str, int, int]] = []  # (kind, indent, end_line_idx)
    total = len(lines)

    def container_of(indent: int, idx: int):
        while containers and (indent <= containers[-1][1] or idx > containers[-1][2]):
            containers.pop()
        return containers[-1] if containers else None

    for idx, raw in enumerate(lines):
        if len(symbols) >= max_symbols:
            break
        stripped = raw.strip()
        if not stripped or stripped.startswith(("#", "//", "/*")):
            continue
        if stripped.startswith("*"):
            # JSDoc 行跳过；但 JS/TS generator 方法（*name(...) {）不能跳过
            if language not in ("javascript", "typescript") or not _JS_METHOD.match(raw):
                continue
        indent = len(raw) - len(raw.lstrip(" \t"))
        cont = container_of(indent, idx)

        if language == "python":
            m = _PY_CLASS.match(raw)
            if m:
                end, closed = _python_body_end(raw, lines, idx, indent)
                symbols.append(Symbol(m.group(1), "class", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append(("class", indent, end))
                continue
            m = _PY_DEF.match(raw)
            if m:
                end, closed = _python_body_end(raw, lines, idx, indent)
                kind = "method" if cont and cont[0] == "class" else "function"
                symbols.append(Symbol(m.group(1), kind, idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append((kind, indent, end))
                continue
        elif language in ("javascript", "typescript"):
            m = _JS_CLASS.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "class", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append(("class", indent, end))
                continue
            m = _JS_INTERFACE.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "interface", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append(("interface", indent, end))
                continue
            if language == "typescript":
                m = _JS_ENUM.match(raw)
                if m:
                    end, closed = _find_block_end(lines, idx)
                    symbols.append(Symbol(m.group(1), "enum", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                    containers.append(("enum", indent, end))
                    continue
            m = _JS_FUNC.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                kind = "method" if cont and cont[0] == "class" else "function"
                symbols.append(Symbol(m.group(1), kind, idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append((kind, indent, end))
                continue
            m = _JS_ARROW.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                kind = "method" if cont and cont[0] == "class" else "function"
                symbols.append(Symbol(m.group(1), kind, idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append((kind, indent, end))
                continue
            if cont and cont[0] == "class" and indent > cont[1]:
                m = _JS_METHOD.match(raw)
                if m:
                    end, closed = _find_block_end(lines, idx)
                    symbols.append(Symbol(_method_name(raw), "method", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                    containers.append(("method", indent, end))
                    continue
        elif language == "go":
            m = _GO_STRUCT.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "struct", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
            m = _GO_INTERFACE.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "interface", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
            m = _GO_METHOD.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "method", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
            m = _GO_FUNC.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "function", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
        elif language == "rust":
            m = _RS_IMPL.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                containers.append(("impl", indent, end))
                continue
            m = _RS_STRUCT.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "struct", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
            m = _RS_ENUM.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "enum", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
            m = _RS_TRAIT.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                symbols.append(Symbol(m.group(1), "trait", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append(("trait", indent, end))
                continue
            m = _RS_FN.match(raw)
            if m:
                if stripped.endswith(";") and "{" not in stripped:
                    continue  # trait/接口中的无体声明（fn foo(...);）不提取
                end, closed = _find_block_end(lines, idx)
                kind = "method" if cont and cont[0] in ("impl", "trait") else "function"
                symbols.append(Symbol(m.group(1), kind, idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                continue
        elif language == "java":
            m = _JAVA_TYPE.match(raw)
            if m:
                end, closed = _find_block_end(lines, idx)
                kind = m.group(1)
                symbols.append(Symbol(m.group(2), kind, idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                containers.append((kind, indent, end))
                continue
            if cont and cont[0] in ("class", "interface", "enum") and indent > cont[1]:
                m = _JAVA_METHOD.match(raw)
                if m:
                    name = _java_method_name(raw)
                    if name not in _JAVA_STOPWORDS:
                        end, closed = _find_block_end(lines, idx)
                        symbols.append(Symbol(name, "method", idx + 1, end + 1, 1.0 if closed else 0.7, _skeleton(raw)))
                        continue

    return [s.to_dict() for s in symbols]


def _skeleton(raw: str) -> str:
    return raw.strip()[:200]


def _method_name(raw: str) -> str:
    m = re.search(r"(?:get\s+|set\s+)?(\w+)\s*\(", raw)
    return m.group(1) if m else "?"


def _java_method_name(raw: str) -> str:
    """从 Java 方法行提取方法名（`(` 前最后一个标识符；判定与提取分离，避免贪婪回溯吃字）。"""
    m = re.search(r"(\w+)\s*\([^)]*\)\s*(?:\{|throws\b)", raw)
    return m.group(1) if m else "?"


# ---------------------------------------------------------------- 预算记账

_BUDGETS: dict[str, dict] = {}


def nav_usage(conv_id: str) -> int:
    return _BUDGETS.get(conv_id, {}).get("tokens", 0)


def nav_charge(conv_id: str, tokens: int) -> None:
    if not conv_id:
        return
    b = _BUDGETS.setdefault(conv_id, {"tokens": 0})
    b["tokens"] += tokens


def nav_limit(conv_id: str, config: dict | None) -> int:
    """累计上限 = 上下文窗口 × cumulative_ratio（规格 §5）。"""
    from backend.orchestration.context_usage import context_window_for_model

    cfg = config or {}
    ratio = float(((cfg.get("nav") or {}).get("budget") or {}).get("cumulative_ratio") or 0.5)
    window = context_window_for_model(_current_model(), cfg)
    return int(window * ratio)


def _current_model() -> str:
    try:
        from backend.core.context import fsm_ctx_var
        fctx = fsm_ctx_var.get()
        if fctx is not None:
            m = getattr(fctx, "active_model", "") or ""
            if m:
                return m
    except Exception:
        pass
    return ""


def nav_can_charge(conv_id: str, tokens: int, config: dict | None) -> bool:
    return nav_usage(conv_id) + tokens <= nav_limit(conv_id, config)


def reset_nav_budget(conv_id: str) -> None:
    _BUDGETS.pop(conv_id, None)


# ---------------------------------------------------------------- 项目索引快照

EXTRACTOR_VERSION = 1


def _load_cache(cache_path: str) -> dict:
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if data.get("version") != EXTRACTOR_VERSION:
            return {}
        return data.get("files") or {}
    except Exception:
        return {}


def _save_cache(cache_path: str, files: dict) -> None:
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        tmp = cache_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"version": EXTRACTOR_VERSION, "files": files}, f, ensure_ascii=False)
        os.replace(tmp, cache_path)
    except Exception:
        pass  # 缓存失败不阻塞主流程


def build_project_index(root: str, config: dict | None, cache_path: str = "") -> dict:
    """项目级轻量目录：文件清单 + 每文件符号数/行数（免费，规格 §4.4）。"""
    cfg = config or {}
    max_chars = int(((cfg.get("nav") or {}).get("extractor") or {}).get("max_chars") or 5000000)
    cache = _load_cache(cache_path) if cache_path else {}
    files: dict = {}
    skipped: list[dict] = []
    total_symbols = 0

    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        for name in sorted(filenames):
            lang = language_for_path(name)
            if not lang:
                continue
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            try:
                st = os.stat(full)
            except OSError:
                continue
            if st.st_size > max_chars:
                skipped.append({"path": rel, "reason": "too_large"})
                continue
            entry = cache.get(rel)
            if entry and entry.get("mtime") == st.st_mtime and entry.get("size") == st.st_size:
                files[rel] = entry
                total_symbols += entry.get("symbols", 0)
                continue
            try:
                with open(full, "rb") as f:
                    head = f.read(16)
                if is_binary_head(head):
                    skipped.append({"path": rel, "reason": "binary"})
                    continue
                with open(full, "r", encoding="utf-8", errors="replace") as f:
                    content = f.read()
                lines = content.splitlines()
                symbols = extract_symbols(lines, lang)
                entry = {"path": rel, "language": lang, "lines": len(lines),
                         "symbols": len(symbols), "mtime": st.st_mtime, "size": st.st_size,
                         "extractor_version": EXTRACTOR_VERSION}
                files[rel] = entry
                total_symbols += len(symbols)
            except Exception:
                skipped.append({"path": rel, "reason": "read_error"})
    if cache_path:
        _save_cache(cache_path, files)
    return {
        "total_files": len(files),
        "total_symbols": total_symbols,
        "files": sorted(files.values(), key=lambda e: e["path"]),
        "skipped": skipped,
    }


# ---------------------------------------------------------------- 文件装载（护栏）

def load_file_lines(path: str, config: dict | None) -> tuple[list[str] | None, str | None, dict]:
    """读文件为行列表，带二进制/大小护栏。返回 (lines, language, error_dict)。"""
    lang = language_for_path(path)
    if not lang:
        return None, None, make_error("NAV_INTERNAL", f"不支持的语言类型: {path}")
    cfg = config or {}
    max_chars = int(((cfg.get("nav") or {}).get("extractor") or {}).get("max_chars") or 5000000)
    try:
        st = os.stat(path)
    except OSError as e:
        return None, None, make_error("NAV_NOT_FOUND", f"文件不存在: {path}", details={"cause": str(e)})
    if st.st_size > max_chars:
        return None, None, make_error("NAV_TOO_LARGE",
                                      f"文件 {st.st_size} 字节超过导航提取上限 {max_chars}，请用 read_large_file 取索引或分段处理")
    try:
        with open(path, "rb") as f:
            head = f.read(16)
        kind = is_binary_head(head)
        if kind:
            return None, None, make_error("NAV_BINARY", f"检测到 {kind} 图片/二进制文件，导航工具只处理文本")
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
    except OSError as e:
        return None, None, make_error("NAV_NOT_FOUND", f"读取失败: {path}", details={"cause": str(e)})
    return content.splitlines(), lang, None


def find_symbol(symbols: list[dict], name: str, kind: str, start: int) -> dict | None:
    """按 name + kind + start_line 定位符号；不唯一时取 range 一致者，仍不唯一取第一个。"""
    exact = [s for s in symbols if s["name"] == name and s["kind"] == kind and s["range"][0] == start]
    if not exact:
        return None
    if len(exact) == 1:
        return exact[0]
    for s in exact:
        if s["range"] == [start, start]:
            return s
    return exact[0]
