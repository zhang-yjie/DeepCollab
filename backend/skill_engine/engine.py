"""skill_engine/engine.py — 通用声明式状态机引擎（纯函数，无外部副作用，§4.2）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from backend.skill_engine.definition import SkillDefinition, TransitionDef


@dataclass
class SkillInstance:
    """技能实例（持久化模型，§4.3）。"""

    instance_id: str
    conversation_id: str
    skill_id: str
    definition_version: str
    state: str
    slots: dict = field(default_factory=dict)
    revision: int = 1
    last_event_id: str = ""
    status: str = "active"  # active | transition_pending | suspended | done | aborted
    turns: int = 0
    pending_transition: Optional[dict] = None
    created_at: str = ""
    updated_at: str = ""

    def to_dict(self) -> dict:
        return {
            "instance_id": self.instance_id,
            "conversation_id": self.conversation_id,
            "skill_id": self.skill_id,
            "definition_version": self.definition_version,
            "state": self.state,
            "slots": self.slots,
            "revision": self.revision,
            "last_event_id": self.last_event_id,
            "status": self.status,
            "turns": self.turns,
            "pending_transition": self.pending_transition,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SkillInstance":
        return cls(
            instance_id=str(d.get("instance_id", "")),
            conversation_id=str(d.get("conversation_id", "")),
            skill_id=str(d.get("skill_id", "")),
            definition_version=str(d.get("definition_version", "")),
            state=str(d.get("state", "")),
            slots=dict(d.get("slots") or {}),
            revision=int(d.get("revision", 1)),
            last_event_id=str(d.get("last_event_id") or ""),
            status=str(d.get("status", "active")),
            turns=int(d.get("turns", 0)),
            pending_transition=d.get("pending_transition"),
            created_at=str(d.get("created_at") or ""),
            updated_at=str(d.get("updated_at") or ""),
        )


def evaluate_guard(expr: Optional[dict], ctx: dict) -> tuple[bool, str]:
    """机械求值结构化 guard（白名单操作符，失败关闭）。

    ctx 为扁平上下文：槽位 + 事实 + 元数据（turns / user_decision /
    tool_result / confirmation_approved）。
    """
    if expr is None:
        return True, ""
    if not isinstance(expr, dict) or len(expr) != 1:
        return False, "guard 格式非法"
    op, args = next(iter(expr.items()))
    if op == "all":
        for i, sub in enumerate(args):
            ok, why = evaluate_guard(sub, ctx)
            if not ok:
                return False, f"all[{i}]: {why}" if why else f"all[{i}] 不满足"
        return True, ""
    if op == "one_of":
        for sub in args:
            ok, _ = evaluate_guard(sub, ctx)
            if ok:
                return True, ""
        return False, "one_of 全部不满足"
    if op == "slot_present":
        v = ctx.get(args)
        if v is None or v == "":
            return False, f"槽位 {args!r} 缺失"
        return True, ""
    if op == "slot_equals":
        name, value = args
        if ctx.get(name) != value:
            return False, f"槽位 {name}={ctx.get(name)!r} ≠ {value!r}"
        return True, ""
    if op == "turns_gte":
        if int(ctx.get("turns", 0)) < args:
            return False, f"轮次 {ctx.get('turns', 0)} < {args}"
        return True, ""
    if op == "user_decision_equals":
        if ctx.get("user_decision") != args:
            return False, f"user_decision={ctx.get('user_decision')!r} ≠ {args!r}"
        return True, ""
    if op == "tool_result_success":
        tr = ctx.get("tool_result")
        if isinstance(tr, dict):
            if tr.get(args) is not True:
                return False, f"tool_result[{args!r}] 未成功"
            return True, ""
        return False, f"tool_result 缺失或格式错误: {tr!r}"
    if op == "confirmation_approved":
        if ctx.get("confirmation_approved") is not True:
            return False, "两阶段确认未获批"
        return True, ""
    return False, f"未知操作符 {op!r}"


def legal_transition(definition: SkillDefinition, from_state: str, to: str) -> Optional[TransitionDef]:
    sd = definition.states.get(from_state)
    if sd is None or sd.final:
        return None
    for t in sd.transitions:
        if t.to == to:
            return t
    return None


def check_transition(definition: SkillDefinition, instance: SkillInstance, to: str,
                     ctx: dict) -> tuple[bool, str, Optional[TransitionDef]]:
    """校验一次转移请求：终态拒绝 + 合法边 + guard 机械求值。
    返回 (ok, reason, tdef)；不满足时状态不变。
    """
    sd = definition.states.get(instance.state)
    if sd is None:
        return False, f"未知状态 {instance.state!r}", None
    if sd.final:
        return False, f"终态 {instance.state} 不可转移", None
    tdef = legal_transition(definition, instance.state, to)
    if tdef is None:
        allowed = [t.to for t in sd.transitions]
        return False, f"非法边: {instance.state}→{to} 不在允许列表 {allowed}", None
    ok, why = evaluate_guard(tdef.guard, ctx)
    if not ok:
        return False, f"guard 拒绝: {why}", tdef
    return True, "", tdef
