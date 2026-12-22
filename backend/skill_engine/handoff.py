"""skill_engine/handoff.py — 交接包声明查询与提交校验（v1 §6，机械校验）。

交接包是结构化工件：每个 handoffs[] 声明 from/to/stage/type/required；
提交时依次校验声明存在 → 阶段匹配 → 来源角色匹配 → 阶段角色一致 →
必填字段齐全。任一失败返回结构化错误码，不产生部分写入。
"""

from __future__ import annotations

from typing import Optional

from backend.skill_engine.definition import HandoffDef, SkillDefinition
from backend.skill_engine.roles import resolve_stage


def find_handoff(definition: SkillDefinition, handoff_type: str) -> Optional[HandoffDef]:
    t = str(handoff_type or "").strip()
    for h in definition.handoffs:
        if h.type == t:
            return h
    return None


def _field_missing(v: object) -> bool:
    if v is None:
        return True
    if isinstance(v, str):
        return not v.strip()
    if isinstance(v, (list, dict, tuple)):
        return len(v) == 0
    return False


def validate_handoff_submission(definition: SkillDefinition, state: str,
                                handoff_type: str, payload: dict,
                                from_role: str) -> tuple[bool, str, dict]:
    """交接包提交校验（stage = 提交时所在阶段）。返回 (ok, error_code, detail)。

    error_code ∈ {"", "handoff_undeclared", "stage_mismatch",
    "from_role_mismatch", "stage_role_mismatch", "to_role_undeclared",
    "required_missing"}。
    """
    h = find_handoff(definition, handoff_type)
    if h is None:
        return False, "handoff_undeclared", {"type": str(handoff_type or "")}
    resolved = resolve_stage(definition, state)
    if resolved.stage != h.stage:
        return False, "stage_mismatch", {"expected_stage": h.stage,
                                         "current_stage": resolved.stage}
    fr = str(from_role or "").strip()
    if h.from_role != fr:
        return False, "from_role_mismatch", {"expected": h.from_role, "actual": fr}
    if resolved.role != h.from_role:
        return False, "stage_role_mismatch", {"stage_role": resolved.role,
                                              "from": h.from_role}
    if definition.roles and h.to_role not in definition.roles:
        return False, "to_role_undeclared", {"to_role": h.to_role}
    payload = payload or {}
    missing = [k for k in h.required if _field_missing(payload.get(k))]
    if missing:
        return False, "required_missing", {"missing": missing}
    return True, "", {"to_role": h.to_role, "required": list(h.required)}
