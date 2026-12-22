"""backend/tools/facade.py — ToolService 工具门面（14 号 §3.3 阶段 5）。

唯一工具入口（13 号 §6.5）：统一 schema 只读视图 + 工具获取 + 过滤器挂点
（ToolVisibilityFilter 等后续挂 ToolService 执行链）。依赖 tool_registry
（基础设施层内部组合，不反向依赖应用层）。
"""

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


class ToolService:
    """工具门面（唯一入口）：

    - list_schemas()：全部工具 schema（经 ToolRegistry.list_schemas 公开遍历）；
    - get(name)：按名取工具；
    - filtered(filter_fn)：应用过滤器（如 ToolVisibilityFilter H5 剔除 delegate）。
    """

    def __init__(self, registry: Any = None) -> None:
        if registry is None:
            from backend.tools.base import tool_registry
            registry = tool_registry
        self._registry = registry
        self._filters: list[Callable[[list], list]] = []

    def list_schemas(self) -> list[dict]:
        schemas = self._registry.list_schemas()
        for f in self._filters:
            try:
                schemas = f(schemas)
            except Exception:
                logger.debug("ToolService filter 异常（fail-open 保留原 schema）")
        return schemas

    def get(self, name: str):
        return self._registry.get(name)

    def add_filter(self, fn: Callable[[list], list]) -> None:
        """注册 schema 过滤器（装饰器挂点：H5 可见性过滤等）。"""
        self._filters.append(fn)



tool_service = ToolService()
