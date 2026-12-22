"""orchestration — Deep Collab 编排层（模式记录 + 锚点通道，§4.1）。

迭代 1 交付：
- state.py：§9.1 PipelineState（mode/need_split/plan_list/active_role + 用户 gate）
- store.py：pipeline_state 表 CRUD
- fsm.py：step() 统一走自主循环（v3.63：模式机制退役，指定角色发言 + 自主循环）
- anchors.py：锚点通道注册表（四通道骨架，迭代 2/4 逐个实现）
- role_runner.py：C 层工具循环原语（声明机制已废弃 §12#15）
- handlers/analyze.py：入口守卫纯函数（0 LLM；判①/判② 已随模式机制退役）
- budget.py：按角色记账 + 预算熔断
"""

from backend.orchestration.state import (
    PipelineState,
    Gate,
    ALL_ROLES,
    compute_collaborators,
)
from backend.orchestration.store import PipelineStore
from backend.orchestration.budget import record_cost, is_budget_exceeded
from backend.orchestration.anchors import anchor_registry, AnchorSpec, AnchorRegistry
from backend.orchestration.handlers.analyze import (
    entry_guard,
    extract_plan_list,
)
from backend.orchestration.emit import emit
from backend.orchestration.context_usage import context_window_for_model

__all__ = [
    "PipelineState",
    "Gate",
    "ALL_ROLES",
    "compute_collaborators",
    "PipelineStore",
    "record_cost",
    "is_budget_exceeded",
    "anchor_registry",
    "AnchorSpec",
    "AnchorRegistry",
    "entry_guard",
    "extract_plan_list",
    "emit",
    "context_window_for_model",
]
