"""skill_engine/roles.py — 角色/阶段/上下文策略解析与校验（v1 §4，机械校验）。

设计约束（docs/skill-package-runtime-v1-design.md §4）：
- 阶段未声明 role → default_role；顶层也未声明 → main（大哥）；
- 阶段未声明 context → default_context；顶层也未声明 → shared_main；
- 未声明上下文策略绝不推断为隔离；
- 校验失败返回结构化错误码，由调用方拒绝动作，不降级为共享上下文。
"""

from __future__ import annotations

from dataclasses import dataclass

from backend.skill_engine.definition import (
    CONTEXT_POLICIES,
    DEFAULT_CONTEXT,
    DEFAULT_ROLE,
    SkillDefinition,
)


@dataclass(frozen=True)
class ResolvedStage:
    state: str
    stage: str
    role: str
    context: str

    @property
    def allow_main_context(self) -> bool:
        return self.context == "shared_main"

    def to_dict(self) -> dict:
        return {"state": self.state, "stage": self.stage, "role": self.role,
                "context": self.context, "allow_main_context": self.allow_main_context}


def resolve_stage(definition: SkillDefinition, state: str) -> ResolvedStage:
    """状态 → 阶段解析：显式 stage > 同名阶段 > 默认（default_role/default_context）。"""
    sdef = definition.states.get(state)
    stage_name = sdef.stage if (sdef is not None and sdef.stage) else state
    stage = definition.stages.get(stage_name)
    if stage is not None:
        return ResolvedStage(state=state, stage=stage.name,
                             role=stage.role, context=stage.context)
    return ResolvedStage(state=state, stage=stage_name,
                         role=definition.default_role or DEFAULT_ROLE,
                         context=definition.default_context or DEFAULT_CONTEXT)


def check_role(definition: SkillDefinition, state: str, role: str,
               capability: str = "") -> tuple[bool, str]:
    """角色校验（§4.3）：角色已声明（或默认 main）、具备所需能力、与阶段声明一致。

    返回 (ok, error_code)；error_code ∈ {"", "role_undeclared",
    "capability_missing", "stage_role_mismatch"}。
    """
    role = str(role or "").strip()
    if not role:
        return False, "role_undeclared"
    if definition.roles and role not in definition.roles:
        return False, "role_undeclared"
    if capability and definition.roles:
        rd = definition.roles.get(role)
        if rd is not None and capability not in rd.capabilities:
            return False, "capability_missing"
    resolved = resolve_stage(definition, state)
    if resolved.role != role:
        return False, "stage_role_mismatch"
    return True, ""


def resolve_context(definition: SkillDefinition, state: str) -> dict:
    """上下文策略解析（§4.2）：非白名单值回退 shared_main 并标记 fallback。"""
    resolved = resolve_stage(definition, state)
    context = resolved.context if resolved.context in CONTEXT_POLICIES else DEFAULT_CONTEXT
    return {"state": resolved.state, "stage": resolved.stage, "role": resolved.role,
            "context": context, "allow_main_context": context == "shared_main",
            "fallback": context != resolved.context}
