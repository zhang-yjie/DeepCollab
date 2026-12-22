"""orchestration/project_index.py — Deep Collab 系统源码索引自动生成与脏检测。

替代人工维护的 PROJECT_INDEX.md：系统启动时对比 git 状态（HEAD hash + 工作区
脏否），源码有变化则重建索引到 data_dir/project_index.md，供 optimization 会话
注入（fsm._inject_source_index_hint）。非 git 环境 fallback 到源码文件 mtime 快照。
"""
import json
import logging
import os
import re
import subprocess
import time

from backend.config import get_data_dir

logger = logging.getLogger(__name__)

SCAN_DIRS = ["backend", "src", "electron", "scripts", "tests"]
EXCLUDE_DIRS = {"__pycache__", ".venv", ".trash", "node_modules", "dist", "data", ".git", "__tests__"}
DOC_LINE_RE = re.compile(r'^\s*(?:"""|\'\'\')')
PATH_PREFIX_RE = re.compile(r'^[\w./-]+\.py\s*[—\-:：]\s*')


def repo_root() -> str:
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def get_index_path() -> str:
    return os.path.join(get_data_dir(), "project_index.md")


def get_state_path() -> str:
    return os.path.join(get_data_dir(), "index_state.json")


def git_signature(root: str):
    try:
        r = subprocess.run(
            ["git", "-C", root, "rev-parse", "HEAD"],
            capture_output=True, text=True, timeout=10,
        )
        if r.returncode != 0:
            return None
        head = r.stdout.strip()
        r2 = subprocess.run(
            ["git", "-C", root, "status", "--porcelain"],
            capture_output=True, text=True, timeout=10,
        )
        dirty = bool(r2.stdout.strip())
        return head, dirty
    except Exception:
        return None


def file_signature(root: str) -> dict:
    sig = {}
    for d in SCAN_DIRS:
        base = os.path.join(root, d)
        if not os.path.isdir(base):
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [x for x in dirnames if x not in EXCLUDE_DIRS]
            for fn in filenames:
                fp = os.path.join(dirpath, fn)
                try:
                    st = os.stat(fp)
                    sig[os.path.relpath(fp, root)] = [st.st_mtime_ns, st.st_size]
                except OSError:
                    continue
    return sig


def _norm_file_map(files) -> dict:
    """规范化文件签名表：JSON 反序列化会把 tuple 变 list，与现场 os.stat 的
    tuple 恒不等，导致 mtime 模式每次启动都误判重建。统一为 [mtime_ns, size]。"""
    if not isinstance(files, dict):
        return {}
    out = {}
    for k, v in files.items():
        if isinstance(v, (list, tuple)) and len(v) == 2:
            try:
                out[str(k)] = [int(v[0]), int(v[1])]
            except (TypeError, ValueError):
                continue
    return out


def current_signature(root: str):
    g = git_signature(root)
    if g is not None:
        head, dirty = g
        return {"kind": "git", "head": head, "dirty": dirty}
    return {"kind": "mtime", "files": file_signature(root)}


def needs_rebuild(state: dict, sig: dict) -> bool:
    if not state:
        return True
    if state.get("kind") != sig.get("kind"):
        return True
    if sig["kind"] == "git":
        return state.get("head") != sig["head"] or bool(state.get("dirty")) != bool(sig["dirty"])
    return _norm_file_map(state.get("files")) != _norm_file_map(sig.get("files"))


def _module_doc(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8") as f:
            src = f.read(4096)
    except (OSError, UnicodeDecodeError):
        return ""
    if not DOC_LINE_RE.match(src):
        return ""
    src = src.lstrip()
    if not src.startswith(('"""', "'''")):
        return ""
    quote = src[:3]
    end = src.find(quote, 3)
    if end == -1:
        return ""
    first = src[3:end].strip().splitlines()
    if not first:
        return ""
    line = first[0].strip()
    m = PATH_PREFIX_RE.match(line)
    if m:
        line = line[m.end():]
    return line


def _tree_lines(root: str, base: str, depth: int, max_depth: int) -> list:
    lines = []
    base_full = os.path.join(root, base)
    try:
        entries = sorted(
            os.listdir(base_full),
            key=lambda x: (not os.path.isdir(os.path.join(base_full, x)), x.lower()),
        )
    except OSError:
        return lines
    for name in entries:
        if name in EXCLUDE_DIRS or name.startswith("."):
            continue
        fp = os.path.join(base_full, name)
        if os.path.isdir(fp):
            lines.append(f"{'  ' * depth}- {name}/")
            if depth < max_depth:
                lines.extend(_tree_lines(root, os.path.join(base, name), depth + 1, max_depth))
        else:
            rel = os.path.join(base, name)
            desc = ""
            if name.endswith(".py"):
                desc = _module_doc(fp)
            line = f"{'  ' * depth}- {name}"
            if desc:
                line += f" — {desc}"
            lines.append(line)
    return lines


def build_index() -> str:
    root = repo_root()
    sig = current_signature(root)
    now = time.strftime("%Y-%m-%d %H:%M:%S")
    parts = [
        "# Deep Collab 系统源码索引（自动生成）",
        "",
        f"> 最近构建：{now}",
    ]
    if sig["kind"] == "git":
        parts.append(f"> git: {sig['head'][:8]}（{'工作区有未提交改动' if sig['dirty'] else '干净'}）")
    else:
        parts.append("> 非 git 环境，按文件 mtime 快照检测")
    parts.append("> 本文件由系统启动时自动重建（源码变化触发），勿手改；改动源码后重启系统即生效。")
    parts.append("")

    pkg_path = os.path.join(root, "package.json")
    if os.path.isfile(pkg_path):
        try:
            with open(pkg_path, "r", encoding="utf-8") as f:
                pkg = json.load(f)
            deps = pkg.get("dependencies") or {}
            dev = pkg.get("devDependencies") or {}
            names = sorted(set(deps) | set(dev))
            parts.append("## 技术栈")
            parts.append(f"- 前端/桌面：{', '.join(names)}")
            parts.append("")
            scripts = pkg.get("scripts") or {}
            parts.append("## 入口与命令")
            for k, v in sorted(scripts.items()):
                parts.append(f"- `{k}` — {v}")
            parts.append("")
        except (OSError, json.JSONDecodeError):
            pass

    parts.append("## 目录结构")
    for d in SCAN_DIRS:
        if os.path.isdir(os.path.join(root, d)):
            parts.append(f"### {d}/")
            parts.extend(_tree_lines(root, d, 1, max_depth=3))
            parts.append("")
    parts.append("## 维护约定")
    parts.append("- 本索引自动生成，任何 agent 改动源码后，系统重启即重建")
    parts.append(f"- 操作规则见 {os.path.join(root, 'AGENTS.md')}")
    return "\n".join(parts)


def ensure_index(force: bool = False) -> bool:
    index_path = get_index_path()
    state_path = get_state_path()
    sig = current_signature(repo_root())
    state = None
    try:
        with open(state_path, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, json.JSONDecodeError):
        state = None
    if not force and not needs_rebuild(state, sig):
        return False
    md = build_index()
    os.makedirs(os.path.dirname(index_path), exist_ok=True)
    with open(index_path, "w", encoding="utf-8") as f:
        f.write(md)
    with open(state_path, "w", encoding="utf-8") as f:
        json.dump(sig, f, ensure_ascii=False)
    logger.info("project index rebuilt: %s", index_path)
    return True
