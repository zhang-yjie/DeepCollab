"""orchestration/confirms.py — ConfirmHandler 注册表（P0-3，13 号设计 §5.3「策略」模式）。

现状 fsm.py:2084-2153 的 confirm_kind 分支（O2）重构为注册表：
新增确认类型 = `register_confirm_handler(kind, fn)` 注册一行。

依赖方向：fsm.py → confirms.py（单向）。注册表只持函数引用，不 import fsm。

handler 签名统一为 `async fn(state, ctx, store) -> PipelineState`。
"""

from typing import Any, Awaitable, Callable, Optional

from backend.orchestration.state import PipelineState


_CONFIRM_HANDLERS: dict[str, Callable[..., Awaitable[PipelineState]]] = {}

DEFAULT_CONFIRM_KIND = "plan"


def register_confirm_handler(kind: str, fn: Callable[..., Awaitable[PipelineState]]) -> None:
    """注册某 confirm_kind 的处理函数（后注册覆盖先注册，支持覆写）。"""
    _CONFIRM_HANDLERS[kind] = fn


def get_confirm_handler(kind: Optional[str]) -> Callable[..., Awaitable[PipelineState]]:
    """按 confirm_kind 取处理函数；未注册 → 回退默认 plan 处理（历史兼容）。"""
    fn = _CONFIRM_HANDLERS.get(kind or "")
    if fn is not None:
        return fn
    return _CONFIRM_HANDLERS[DEFAULT_CONFIRM_KIND]


def registered_confirm_kinds() -> list[str]:
    """已注册确认类型列表（诊断/测试用）。"""
    return sorted(_CONFIRM_HANDLERS)
