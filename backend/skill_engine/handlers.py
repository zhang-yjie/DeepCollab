"""skill_engine/handlers.py — 技能轮次处理器注册表（v1 §5/§11）。

Skill 包在 front matter 声明 turn_handler: <name>；服务端模块启动时按名称注册
处理器（白名单注册表，包不能引用任意代码）。通用底座不含 if skill_id == ...
业务分支：聊天入口按 定义.turn_handler → 注册表 解析轮次处理器。
"""

from __future__ import annotations

from typing import Any, Callable, Optional


# 处理器签名：async handler(conv_id, content, emit_fn, **kwargs) -> dict
# 返回 {"handled": bool, ...}；handled=False 时调用方回退 Solo 主链。
TurnHandler = Callable[..., Any]

_TURN_HANDLERS: dict[str, TurnHandler] = {}


def register_turn_handler(name: str, handler: TurnHandler) -> None:
    """按名称注册轮次处理器（服务端白名单；同名重复注册以后注册者为准）。"""
    n = str(name or "").strip()
    if not n or any(c.isspace() for c in n):
        raise ValueError(f"turn_handler 名称非法: {name!r}")
    if not callable(handler):
        raise TypeError("turn_handler 必须可调用")
    _TURN_HANDLERS[n] = handler


def get_turn_handler(name: str) -> Optional[TurnHandler]:
    return _TURN_HANDLERS.get(str(name or "").strip())


def registered_turn_handlers() -> tuple[str, ...]:
    return tuple(sorted(_TURN_HANDLERS))
