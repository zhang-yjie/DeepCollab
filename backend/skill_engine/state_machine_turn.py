"""通用状态机技能轮次处理器。

状态机技能没有业务代码处理器时，仍由现有主模型工具循环执行；本模块只负责
把技能包指令和当前状态注入本轮上下文，并确保技能控制权不会静默回退 Solo。
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Awaitable, Callable

logger = logging.getLogger(__name__)
EmitFn = Callable[[dict], Awaitable[None]]


def _render_placeholders(text: str) -> str:
    """技能手册占位符渲染：<EXPERIENCE_DIR> / <EXPERIENCE_BACKUP_DIR> → 本机真实路径。"""
    if not text or ("<EXPERIENCE_DIR>" not in text
                    and "<EXPERIENCE_BACKUP_DIR>" not in text):
        return text
    try:
        from backend.memory.experience import (
            get_experience_backup_dir,
            get_experience_dir,
        )

        text = text.replace("<EXPERIENCE_BACKUP_DIR>", get_experience_backup_dir())
        text = text.replace("<EXPERIENCE_DIR>", get_experience_dir())
    except Exception:
        logger.warning("技能手册占位符渲染失败（保留原样）")
    return text


def read_skill_instructions(definition: Any) -> str:
    """读取技能包 SKILL.md 正文（剥 front matter、渲染路径占位符）。"""
    package_dir = str(getattr(definition, "package_dir", "") or "")
    if not package_dir:
        return ""
    try:
        text = (Path(package_dir) / "SKILL.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end >= 0:
            text = text[end + 4:]
    return _render_placeholders(text.strip())


async def run_state_machine_turn(conv_id: str, content: str, emit_fn: EmitFn,
                                 *, state: Any = None, ctx: Any = None,
                                 store: Any = None, definition: Any = None) -> dict:
    """执行一轮通用状态机技能；异常也保持技能控制权。"""
    if state is None or ctx is None or store is None or definition is None:
        return {"handled": True, "ok": False, "reason": "execution_context_missing"}
    ctx.skill_definition = definition
    ctx.skill_instructions = read_skill_instructions(definition)
    instance = None
    try:
        from backend.skill_engine.service import get_skill_service
        instance = get_skill_service().runtime.arbiter.active_instance(conv_id)
    except Exception:
        pass
    ctx.skill_state = getattr(instance, "state", "")
    ctx.skill_instance_id = getattr(instance, "instance_id", "")
    ctx.user_message = content
    try:
        from backend.orchestration.fsm import step

        await step(state, ctx, store)
        return {"handled": True, "ok": not bool(state.abort_reason),
                "state": getattr(state, "mode", "") or "skill"}
    except Exception as exc:
        logger.exception("conv=%s 通用状态机技能轮次执行失败", conv_id)
        try:
            await emit_fn({"type": "assistant_message", "conversation_id": conv_id,
                           "role": "main", "speaker": "main",
                           "content": f"技能流程执行失败：{exc}"})
        except Exception:
            pass
        return {"handled": True, "ok": False, "reason": "executor_error",
                "error": str(exc)}
