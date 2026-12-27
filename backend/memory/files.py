"""记忆文件管理模块 — 全局记忆 + 项目记忆。

每个记忆文件是纯 Markdown 格式，用户可以手动编辑，AI 也可自动维护。
每次对话时将文件内容作为独立的 system 消息注入到 llm_messages 中。

默认路径：
- 全局记忆：~/.deepcollab/memory/global.md （跨项目共享）
- 项目记忆：<workspace>/.deepcollab/memory/project.md （项目独享）

v3.23（2026-08）：隐藏目录 .superguy → .deepcollab；旧路径文件仍可读（兼容，保存即落到新路径）。
"""

import os
from pathlib import Path

from backend.core.hidden_dirs import hide_meta_dir


_LEGACY_DIR = ".superguy"


def _default_global_memory_path() -> str:
    """默认全局记忆路径：~/.deepcollab/memory/global.md"""
    home = Path.home()
    return str(home / ".deepcollab" / "memory" / "global.md")


def _default_project_memory_path(workspace: str) -> str:
    """默认项目记忆路径：<workspace>/.deepcollab/memory/project.md"""
    return os.path.join(workspace, ".deepcollab", "memory", "project.md")


def resolve_global_memory_path(config: dict) -> str:
    """解析全局记忆文件路径。
    
    优先级：config.global_memory_path > 默认路径。
    返回空字符串表示未配置/不使用全局记忆。
    """
    path = config.get("global_memory_path", "")
    if path:
        return path
    
    return _default_global_memory_path()


def resolve_project_memory_path(config: dict, workspace: str = "") -> str:
    """解析项目记忆文件路径。
    
    优先级：config.project_memory_path > <workspace>/.deepcollab/memory/project.md。
    无工作区时返回空字符串。
    """
    if not workspace:
        return ""
    path = config.get("project_memory_path", "")
    if path:
        return path
    return _default_project_memory_path(workspace)


def load_memory_file(path: str) -> str:
    """读取记忆文件内容。文件不存在或读取失败返回空字符串。

    v3.23 兼容：新路径（.deepcollab）文件不存在时回退读旧路径（.superguy）——
    改名前的旧数据不丢；保存时写新路径（save_memory_file 自动建目录），下次即走新路径。
    """
    if not path:
        return ""
    try:
        p = Path(path)
        if p.is_file():
            return p.read_text(encoding="utf-8").strip()
        if ".deepcollab" in str(path):
            lp = Path(str(path).replace(".deepcollab", _LEGACY_DIR))
            if lp.is_file():
                return lp.read_text(encoding="utf-8").strip()
        return ""
    except Exception:
        return ""


def save_memory_file(path: str, content: str) -> bool:
    """写入记忆文件。自动创建父目录。返回是否成功。"""
    if not path:
        return False
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        hide_meta_dir(p.parent)
        p.write_text(content, encoding="utf-8")
        return True
    except Exception:
        return False


def ensure_memory_file(path: str) -> bool:
    """空记忆文件兜底：文件不存在时创建 0 字节空文件（不写模板占位，避免非空内容每轮进上下文）。

    已存在时不动作；旧路径（.superguy）下有同源文件时也不创建——新路径写空文件会让
    load_memory_file 的旧路径回退失效，反而丢内容。返回文件是否已就绪。
    """
    if not path:
        return False
    try:
        p = Path(path)
        if p.is_file():
            return True
        if ".deepcollab" in str(path):
            legacy = Path(str(path).replace(".deepcollab", _LEGACY_DIR))
            if legacy.is_file():
                return False
        p.parent.mkdir(parents=True, exist_ok=True)
        hide_meta_dir(p.parent)
        p.write_text("", encoding="utf-8")
        return True
    except Exception:
        return False


PROJECT_MEMORY_TEMPLATE = """\
# 项目记忆

## 目标
（项目要达成的目标）

## 约束
（硬约束：禁止事项、边界）

## 技术栈
（语言/框架/工具）

## 决策记录
- 日期｜决策｜理由

## 约定
（协作/编码/交付约定）
"""


def ensure_project_memory_template(path: str) -> str:
    """项目记忆文件不存在时写入模板（§5.2）。返回实际内容（模板或已有内容）。"""
    if not path:
        return ""
    existing = load_memory_file(path)
    if existing:
        return existing
    save_memory_file(path, PROJECT_MEMORY_TEMPLATE)
    return PROJECT_MEMORY_TEMPLATE


def append_memory_file(path: str, fragment: str) -> bool:
    """向记忆文件追加一段内容（以分隔线分隔）。"""
    existing = load_memory_file(path)
    if existing:
        new_content = existing + f"\n\n---\n\n{fragment.strip()}"
    else:
        new_content = fragment.strip()
    return save_memory_file(path, new_content)
