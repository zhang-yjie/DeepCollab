"""迭代 20（详细设计 11 §3.7）：prompts 写白名单校验（落盘受限）。

保护规则（Q1 拍板：系统级 prompt 禁止自动进化）：
- v3.63：skills/ 子目录已随 skill 机制退役删除——白名单只剩 expertise；
- 硬拒绝：backend/prompts/personas、templates、guides 等系统级资产；
- 路径安全：绝对路径规范化 + 必须在 prompts/ 根内（防 .. 穿越）。
"""
import os

_ALLOWED_SUBDIRS = ("expertise",)


def prompts_root() -> str:
    """backend/prompts 目录绝对路径（本文件位于 backend/evolution/whitelist.py）。"""
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "prompts")


def is_prompt_path(abs_path: str) -> bool:
    """目标是否位于 backend/prompts/ 内（保护范围判定，不校验白名单）。"""
    try:
        target = os.path.realpath(abs_path)
    except Exception:
        return False
    root = os.path.realpath(prompts_root())
    return target.startswith(root + os.sep)


def validate_prompt_target(abs_path: str) -> bool:
    """规范化路径后必须直接位于 prompts/expertise 下（v3.63：skills 已删除）；
    personas/core/guides/穿越 → False。"""
    try:
        target = os.path.realpath(abs_path)
    except Exception:
        return False
    root = os.path.realpath(prompts_root())
    if not target.startswith(root + os.sep):
        return False
    rel = os.path.relpath(target, root)
    parts = rel.split(os.sep)
    if len(parts) != 2:
        return False  
    subdir, fname = parts
    if subdir not in _ALLOWED_SUBDIRS:
        return False
    return True
