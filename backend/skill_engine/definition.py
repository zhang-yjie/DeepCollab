"""skill_engine/definition.py — 声明式 Skill 定义结构与校验（§4.1，失败关闭）。

Skill Package Runtime v1（docs/skill-package-runtime-v1-design.md）扩展：
- SKILL.md YAML front matter：触发词、角色、阶段、上下文策略、turn_handler；
- workflow.json：handoffs / consultation / schema_version / state.stage；
- 默认值固化（§4.1）：未声明角色 → main（大哥），未声明上下文 → shared_main，
  绝不把未声明推断为隔离。
"""

from __future__ import annotations

import json
import unicodedata
from dataclasses import dataclass
from typing import Any, Optional

import yaml


SCHEMA_VERSION = "skill-package.v1"
CONTEXT_POLICIES = frozenset({"shared_main", "isolated"})
DEFAULT_ROLE = "main"
DEFAULT_CONTEXT = "shared_main"
CONSULTATION_RETURNS = frozenset({"caller_context"})


GUARD_OPS = frozenset({
    "all", "one_of", "slot_present", "slot_equals", "turns_gte",
    "user_decision_equals", "tool_result_success", "confirmation_approved",
})


@dataclass(frozen=True)
class TransitionDef:
    to: str
    guard: Optional[dict] = None
    risky: bool = False

    def to_dict(self) -> dict:
        d: dict = {"to": self.to}
        if self.guard is not None:
            d["guard"] = self.guard
        if self.risky:
            d["risky"] = True
        return d


@dataclass(frozen=True)
class StateDef:
    name: str
    final: bool = False
    transitions: tuple[TransitionDef, ...] = ()
    stage: str = ""  # 所属阶段名；空 = 自动阶段（阶段名即状态名）

    def to_dict(self) -> dict:
        d: dict = {"name": self.name, "final": self.final}
        if self.transitions:
            d["allowed_transitions"] = [t.to_dict() for t in self.transitions]
        if self.stage:
            d["stage"] = self.stage
        return d


@dataclass(frozen=True)
class RoleDef:
    name: str
    label: str = ""
    capabilities: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"name": self.name, "label": self.label,
                "capabilities": list(self.capabilities)}


@dataclass(frozen=True)
class StageDef:
    name: str
    role: str = DEFAULT_ROLE
    context: str = DEFAULT_CONTEXT

    def to_dict(self) -> dict:
        return {"name": self.name, "role": self.role, "context": self.context}


@dataclass(frozen=True)
class FlowStageDef:
    """协作流程型技能的阶段声明（front matter flow 项）。"""
    id: str
    title: str
    stage_type: str  # plan | task
    role: str
    accept_role: str  # 阶段验收角色；缺省专家兜底在解析时固化
    content: str
    exit: str

    def to_dict(self) -> dict:
        d: dict = {"id": self.id, "title": self.title, "type": self.stage_type,
                   "role": self.role, "accept_role": self.accept_role}
        if self.content:
            d["content"] = self.content
        if self.exit:
            d["exit"] = self.exit
        return d


@dataclass(frozen=True)
class FinalAcceptDef:
    """协作流程型技能的任务验收声明（front matter final_accept）。"""
    role: str
    exit: str

    def to_dict(self) -> dict:
        d: dict = {"exit": self.exit}
        if self.role:
            d["role"] = self.role
        return d


@dataclass(frozen=True)
class HandoffDef:
    from_role: str
    to_role: str
    stage: str
    type: str
    required: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"from": self.from_role, "to": self.to_role, "stage": self.stage,
                "type": self.type, "required": list(self.required)}


@dataclass(frozen=True)
class ConsultationDef:
    enabled: bool = False
    allowed_roles: tuple[str, ...] = ()
    answer_role: str = ""
    return_context: str = "caller_context"
    max_depth: int = 1
    timeout_seconds: int = 0

    def to_dict(self) -> dict:
        return {"enabled": self.enabled, "allowed_roles": list(self.allowed_roles),
                "answer_role": self.answer_role, "return": self.return_context,
                "max_depth": self.max_depth, "timeout_seconds": self.timeout_seconds}


@dataclass(frozen=True)
class SkillDefinition:
    skill_id: str
    name: str
    version: str
    description: str
    initial: str
    states: dict[str, StateDef]
    slots: tuple[dict, ...] = ()
    source: str = ""
    # §13.1 标准 Skill Package（阶段 6）
    kind: str = "state_machine"  # state_machine | normal
    package_dir: str = ""
    resources: tuple[str, ...] = ()
    template_of: str = ""  # 阶段 8：声明为某基 Skill 的收窄模板（空 = 非模板）
    # Skill Package Runtime v1（front matter 权威：角色/阶段/触发词）
    schema_version: str = ""
    triggers: tuple[str, ...] = ()
    default_role: str = DEFAULT_ROLE
    default_context: str = DEFAULT_CONTEXT
    roles: dict[str, RoleDef] = None  # type: ignore[assignment]
    stages: dict[str, StageDef] = None  # type: ignore[assignment]
    handoffs: tuple[HandoffDef, ...] = ()
    consultation: Optional[ConsultationDef] = None
    turn_handler: str = ""
    workflow: Optional["WorkflowV2Def"] = None
    flow: tuple[FlowStageDef, ...] = ()
    final_accept: Optional[FinalAcceptDef] = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "roles", dict(self.roles or {}))
        object.__setattr__(self, "stages", dict(self.stages or {}))

    @property
    def definition_version(self) -> str:
        return f"v{self.version}"

    def final_states(self) -> frozenset[str]:
        return frozenset(sname for sname, s in self.states.items() if s.final)

    def to_dict(self) -> dict:
        d = {
            "id": self.skill_id,
            "name": self.name,
            "version": self.version,
            "description": self.description,
            "initial": self.initial,
            "states": {n: s.to_dict() for n, s in self.states.items()},
            "slots": list(self.slots),
            "source": self.source,
        }
        if self.kind != "state_machine":
            d["kind"] = self.kind
        if self.package_dir:
            d["package_dir"] = self.package_dir
        if self.resources:
            d["resources"] = list(self.resources)
        if self.template_of:
            d["template_of"] = self.template_of
        if self.schema_version:
            d["schema_version"] = self.schema_version
        if self.triggers:
            d["triggers"] = list(self.triggers)
        if self.roles:
            d["roles"] = {n: r.to_dict() for n, r in self.roles.items()}
        if self.stages:
            d["stages"] = {n: s.to_dict() for n, s in self.stages.items()}
        if self.handoffs:
            d["handoffs"] = [h.to_dict() for h in self.handoffs]
        if self.consultation is not None:
            d["consultation"] = self.consultation.to_dict()
        if self.turn_handler:
            d["turn_handler"] = self.turn_handler
        if self.workflow is not None:
            d["workflow"] = self.workflow.to_summary()
        if self.flow:
            d["flow"] = [s.to_dict() for s in self.flow]
        if self.final_accept is not None:
            d["final_accept"] = self.final_accept.to_dict()
        return d


def normalize_trigger(text: str) -> str:
    """触发词/消息规范化：NFKC + 去首尾空白 + casefold（中文不受影响）。"""
    return unicodedata.normalize("NFKC", str(text or "")).strip().casefold()


def parse_skill_front_matter(text: str) -> tuple[dict, str, list[str]]:
    """解析 SKILL.md 头部 YAML front matter（首行 --- 界定）。

    返回 (meta, body, errors)；无 front matter 返回 ({}, 原文, [])。
    解析失败 fail-closed（errors 非空，meta 为空）。
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text, []
    end = None
    for i in range(1, min(len(lines), 2000)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}, text, ["front matter 未找到结束标记 ---（fail-closed）"]
    meta_text = "\n".join(lines[1:end])
    body = "\n".join(lines[end + 1:])
    try:
        meta = yaml.safe_load(meta_text)
    except Exception as e:
        return {}, text, [f"front matter YAML 解析失败: {e}"]
    if meta is None:
        meta = {}
    if not isinstance(meta, dict):
        return {}, text, ["front matter 必须是键值映射"]
    return meta, body, []


def normalize_package_meta(meta: dict, errors: list[str]) -> dict:
    """front matter → SkillDefinition 规范化字段（默认值在此固化，§4.1）。

    校验错误追加进 errors（调用方 fail-closed）；返回字段字典：
    schema_version / triggers / default_role / default_context / roles /
    stages / turn_handler。
    """
    fields: dict = {"schema_version": "", "triggers": (), "default_role": DEFAULT_ROLE,
                    "default_context": DEFAULT_CONTEXT, "roles": {}, "stages": {},
                    "turn_handler": "", "flow": (), "final_accept": None}
    sv = str(meta.get("schema_version") or "").strip()
    if sv and sv != SCHEMA_VERSION:
        errors.append(f"schema_version {sv!r} 未知（支持 {SCHEMA_VERSION!r}）")
        return fields
    fields["schema_version"] = sv or SCHEMA_VERSION

    triggers_raw = meta.get("triggers") or []
    if not isinstance(triggers_raw, list):
        errors.append("triggers 必须是字符串数组")
    else:
        seen: set[str] = set()
        out: list[str] = []
        for t in triggers_raw:
            if not isinstance(t, str):
                errors.append(f"triggers 项必须是字符串: {t!r}")
                continue
            nt = normalize_trigger(t)
            if not nt:
                errors.append("触发词不能是空字符串")
                continue
            if nt in seen:
                continue
            seen.add(nt)
            out.append(t.strip())
        if len(out) > 1:
            errors.append(f"triggers 只能声明一个触发词（当前 {len(out)} 个）")
        fields["triggers"] = tuple(out)

    roles_raw = meta.get("roles") or {}
    if not isinstance(roles_raw, dict):
        errors.append("roles 必须是键值映射")
        roles_raw = {}
    roles: dict[str, RoleDef] = {}
    for rname, rdef in roles_raw.items():
        rname = str(rname).strip()
        if not rname:
            errors.append("角色名不能为空")
            continue
        if rname in roles:
            errors.append(f"重复角色: {rname}")
            continue
        rdef = rdef if isinstance(rdef, dict) else {}
        if not isinstance(rdef, dict):
            errors.append(f"roles.{rname} 必须是映射")
            rdef = {}
        caps_raw = rdef.get("capabilities") or []
        if not isinstance(caps_raw, list):
            errors.append(f"roles.{rname}.capabilities 必须是字符串数组")
            caps_raw = []
        caps = tuple(str(c).strip() for c in caps_raw if str(c).strip())
        roles[rname] = RoleDef(name=rname, label=str(rdef.get("label") or "").strip(),
                               capabilities=caps)
    default_role = str(meta.get("default_role") or "").strip()
    if roles:
        default_role = default_role or DEFAULT_ROLE
        if default_role not in roles:
            errors.append(f"default_role {default_role!r} 未在 roles 中声明")
    else:
        default_role = DEFAULT_ROLE
    fields["default_role"] = default_role
    fields["roles"] = roles

    default_context = str(meta.get("default_context") or "").strip() or DEFAULT_CONTEXT
    if default_context not in CONTEXT_POLICIES:
        errors.append(f"default_context {default_context!r} 非白名单值 "
                      f"{sorted(CONTEXT_POLICIES)}")
        default_context = DEFAULT_CONTEXT
    fields["default_context"] = default_context

    stages_raw = meta.get("stages") or {}
    if not isinstance(stages_raw, dict):
        errors.append("stages 必须是键值映射")
        stages_raw = {}
    stages: dict[str, StageDef] = {}
    for sname, sdef in stages_raw.items():
        sname = str(sname).strip()
        if not sname:
            errors.append("阶段名不能为空")
            continue
        if sname in stages:
            errors.append(f"重复阶段: {sname}")
            continue
        sdef = sdef if isinstance(sdef, dict) else {}
        if not isinstance(sdef, dict):
            errors.append(f"stages.{sname} 必须是映射")
            sdef = {}
        role = str(sdef.get("role") or "").strip() or default_role
        if roles and role not in roles:
            errors.append(f"stages.{sname}.role {role!r} 未在 roles 中声明")
        context = str(sdef.get("context") or "").strip() or default_context
        if context not in CONTEXT_POLICIES:
            errors.append(f"stages.{sname}.context {context!r} 非白名单值 "
                          f"{sorted(CONTEXT_POLICIES)}")
            context = default_context
        stages[sname] = StageDef(name=sname, role=role, context=context)
    fields["stages"] = stages

    th = str(meta.get("turn_handler") or "").strip()
    if th and (any(c.isspace() for c in th) or len(th) > 64):
        errors.append(f"turn_handler {th!r} 非法（不得含空白且不超过 64 字符）")
        th = ""
    fields["turn_handler"] = th
    fields["flow"], fields["final_accept"] = _parse_flow_meta(meta, roles, fields, errors)
    return fields


def _parse_flow_meta(meta: dict, roles: dict, fields: dict,
                     errors: list[str]) -> tuple[tuple[FlowStageDef, ...],
                                                 Optional[FinalAcceptDef]]:
    """协作流程型技能（front matter flow 阶段表）解析与校验（规范第 8 节）。

    无 flow 键 → 不是协作流程型，返回空（普通/状态机技能不受影响）。
    fail-closed：任何一项违规追加进 errors。
    """
    if "flow" not in meta:
        return (), None
    raw = meta.get("flow")
    if raw is None:
        return (), None
    if not isinstance(raw, list) or not raw:
        errors.append("flow 必须是非空列表")
        return (), None
    if fields["turn_handler"] != "collaboration":
        errors.append("协作流程型技能 turn_handler 必须为 collaboration")
    if not fields["triggers"]:
        errors.append("协作流程型技能 triggers 必须非空")
    if not fields["default_role"]:
        errors.append("协作流程型技能 default_role 必须非空")
    if fields["default_role"] not in roles:
        errors.append(f"default_role {fields['default_role']!r} 未在 roles 中声明")
    seen: set[str] = set()
    out: list[FlowStageDef] = []
    for i, item in enumerate(raw):
        path = f"flow[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{path}: 必须是映射")
            continue
        sid = str(item.get("id") or "").strip()
        if not sid:
            errors.append(f"{path}.id 不能为空")
        elif sid in seen:
            errors.append(f"{path}.id {sid!r} 重复")
        else:
            seen.add(sid)
        title = str(item.get("title") or "").strip()
        if not title:
            errors.append(f"{path}.title 不能为空")
        stype = str(item.get("type") or "task").strip().lower()
        if stype not in ("plan", "task"):
            errors.append(f"{path}.type {stype!r} 非法（支持 plan/task）")
            stype = "task"
        role = str(item.get("role") or "").strip() or fields["default_role"]
        if role not in roles:
            errors.append(f"{path}.role {role!r} 未在 roles 中声明")
        accept_role = str(item.get("accept_role") or "").strip()
        if accept_role:
            if accept_role not in roles:
                errors.append(f"{path}.accept_role {accept_role!r} 未在 roles 中声明")
        else:
            accept_role = "expert"
            if "expert" not in roles:
                errors.append(f"{path} 未声明 accept_role 且 roles 缺 expert（缺省兜底不可用）")
        out.append(FlowStageDef(
            id=sid, title=title, stage_type=stype, role=role,
            accept_role=accept_role,
            content=str(item.get("content") or "").strip(),
            exit=str(item.get("exit") or "").strip()))
    fa_raw = meta.get("final_accept")
    fa: Optional[FinalAcceptDef] = None
    if fa_raw is not None:
        if not isinstance(fa_raw, dict):
            errors.append("final_accept 必须是映射")
        else:
            fa_exit = str(fa_raw.get("exit") or "").strip()
            if not fa_exit:
                errors.append("final_accept.exit 不能为空")
            fa_role = str(fa_raw.get("role") or "").strip() or "expert"
            if fa_role not in roles:
                if fa_role == "expert":
                    errors.append("final_accept 未声明 role 且 roles 缺 expert（缺省兜底不可用）")
                else:
                    errors.append(f"final_accept.role {fa_role!r} 未在 roles 中声明")
            fa = FinalAcceptDef(role=fa_role, exit=fa_exit)
    if fa is None:
        errors.append("missing final_accept")
    return tuple(out), fa


def make_normal_skill(skill_id: str, name: str, version: str, description: str,
                      source: str = "", package_dir: str = "",
                      resources: tuple[str, ...] = ()) -> SkillDefinition:
    """构造普通方法型 Skill 定义（§3.2：只有 SKILL.md，无持久化状态机）。"""
    return SkillDefinition(
        skill_id=skill_id,
        name=name,
        version=version,
        description=description,
        initial="",
        states={},
        slots=(),
        source=source,
        kind="normal",
        package_dir=package_dir,
        resources=tuple(resources),
    )


def _validate_guard_expr(expr: Any, errors: list[str], path: str) -> None:
    if not isinstance(expr, dict) or len(expr) != 1:
        errors.append(f"{path}: guard 必须是恰好一个操作符的对象")
        return
    op, args = next(iter(expr.items()))
    if op not in GUARD_OPS:
        errors.append(f"{path}: guard 操作符 {op!r} 不在白名单 {sorted(GUARD_OPS)}")
        return
    if op in ("all", "one_of"):
        if not isinstance(args, list) or not args:
            errors.append(f"{path}: guard {op} 必须是非空数组")
            return
        for i, sub in enumerate(args):
            _validate_guard_expr(sub, errors, f"{path}.{op}[{i}]")
    elif op == "slot_present":
        if not isinstance(args, str) or not args:
            errors.append(f"{path}: guard slot_present 参数必须是非空字符串")
    elif op == "slot_equals":
        if not isinstance(args, list) or len(args) != 2 or not isinstance(args[0], str) or not args[0]:
            errors.append(f"{path}: guard slot_equals 参数必须是 [字段名, 值]")
    elif op == "turns_gte":
        if not isinstance(args, int) or isinstance(args, bool) or args < 0:
            errors.append(f"{path}: guard turns_gte 参数必须是非负整数")
    elif op == "user_decision_equals":
        if args is None or isinstance(args, (dict, list)):
            errors.append(f"{path}: guard user_decision_equals 参数必须是标量值")
    elif op == "tool_result_success":
        if not isinstance(args, str) or not args:
            errors.append(f"{path}: guard tool_result_success 参数必须是操作 ID")
    elif op == "confirmation_approved":
        return


def parse_definition(data: Any, source: str = "") -> tuple[Optional[SkillDefinition], list[str]]:
    """结构校验并构造 SkillDefinition。失败返回 (None, errors)，不抛出。"""
    errors: list[str] = []
    if not isinstance(data, dict):
        return None, ["定义必须是 JSON 对象"]
    for key in ("id", "name", "version", "initial", "states"):
        if data.get(key) in (None, ""):
            errors.append(f"缺少必填字段: {key}")
    if errors:
        return None, errors
    sv = str(data.get("schema_version") or "").strip()
    if sv and sv != SCHEMA_VERSION:
        errors.append(f"schema_version {sv!r} 未知（支持 {SCHEMA_VERSION!r}）")
        return None, errors
    states_raw = data.get("states")
    states: dict[str, StateDef] = {}
    final_count = 0
    if not isinstance(states_raw, dict) or not states_raw:
        errors.append("states 必须是包含至少一个状态的对象")
    else:
        for sname, sdef in states_raw.items():
            if not isinstance(sdef, dict):
                errors.append(f"states.{sname}: 必须是对象")
                continue
            final = bool(sdef.get("final", False))
            transitions_raw = sdef.get("allowed_transitions") or []
            transitions: list[TransitionDef] = []
            if not isinstance(transitions_raw, list):
                errors.append(f"states.{sname}: allowed_transitions 必须是数组")
                transitions_raw = []
            for i, t in enumerate(transitions_raw):
                if not isinstance(t, dict) or not t.get("to"):
                    errors.append(f"states.{sname}.allowed_transitions[{i}]: 缺少 to")
                    continue
                guard = t.get("guard")
                if guard is not None:
                    _validate_guard_expr(guard, errors, f"states.{sname}.allowed_transitions[{i}]")
                transitions.append(TransitionDef(
                    to=str(t["to"]), guard=guard, risky=bool(t.get("risky", False))))
            if final:
                final_count += 1
            elif not transitions:
                errors.append(f"states.{sname}: 非终态但缺少 allowed_transitions")
            stage = str(sdef.get("stage") or "").strip()
            states[sname] = StateDef(name=sname, final=final,
                                     transitions=tuple(transitions), stage=stage)
    if states_raw:
        initial = str(data["initial"])
        if initial not in states:
            errors.append(f"initial {initial!r} 不在 states 中")
        for sname, sdef in states.items():
            for tdef in sdef.transitions:
                if tdef.to not in states:
                    errors.append(f"states.{sname}: 转移目标 {tdef.to!r} 不存在")
        if final_count < 1:
            errors.append("至少需要一个 final 状态")
    slots = data.get("slots") or []
    if not isinstance(slots, list):
        errors.append("slots 必须是数组")
        slots = []
    if errors:
        return None, errors
    handoffs_raw = data.get("handoffs") or []
    handoffs: list[HandoffDef] = []
    if not isinstance(handoffs_raw, list):
        errors.append("handoffs 必须是数组")
    else:
        for i, h in enumerate(handoffs_raw):
            if not isinstance(h, dict):
                errors.append(f"handoffs[{i}]: 必须是对象")
                continue
            missing = [k for k in ("from", "to", "stage", "type")
                       if not str(h.get(k) or "").strip()]
            if missing:
                errors.append(f"handoffs[{i}]: 缺少必填字段 {missing}")
                continue
            req = h.get("required") or []
            if not isinstance(req, list) or any(not str(r).strip() for r in req):
                errors.append(f"handoffs[{i}].required: 必须是非空字符串数组")
                continue
            handoffs.append(HandoffDef(
                from_role=str(h["from"]).strip(), to_role=str(h["to"]).strip(),
                stage=str(h["stage"]).strip(), type=str(h["type"]).strip(),
                required=tuple(str(r).strip() for r in req)))
    consultation: Optional[ConsultationDef] = None
    cons_raw = data.get("consultation")
    if cons_raw is not None:
        if not isinstance(cons_raw, dict):
            errors.append("consultation: 必须是对象")
        else:
            enabled = bool(cons_raw.get("enabled", False))
            allowed = cons_raw.get("allowed_roles") or []
            if not isinstance(allowed, list) or any(not str(r).strip() for r in allowed):
                errors.append("consultation.allowed_roles: 必须是非空字符串数组")
                allowed = []
            answer_role = str(cons_raw.get("answer_role") or "").strip()
            ret = str(cons_raw.get("return") or "caller_context").strip()
            if ret not in CONSULTATION_RETURNS:
                errors.append(f"consultation.return {ret!r} 不支持"
                              f"（{sorted(CONSULTATION_RETURNS)}）")
            max_depth = cons_raw.get("max_depth", 1)
            if not isinstance(max_depth, int) or isinstance(max_depth, bool) or max_depth < 1:
                errors.append("consultation.max_depth: 必须是 ≥1 的整数")
                max_depth = 1
            timeout = cons_raw.get("timeout_seconds", 0)
            if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 0:
                errors.append("consultation.timeout_seconds: 必须是非负整数")
                timeout = 0
            if enabled and not answer_role:
                errors.append("consultation.enabled 为 true 时 answer_role 必填")
            consultation = ConsultationDef(
                enabled=enabled,
                allowed_roles=tuple(str(r).strip() for r in allowed if str(r).strip()),
                answer_role=answer_role, return_context=ret,
                max_depth=max_depth, timeout_seconds=timeout)
    if errors:
        return None, errors
    return SkillDefinition(
        skill_id=str(data["id"]),
        name=str(data["name"]),
        version=str(data["version"]),
        description=str(data.get("description") or ""),
        initial=str(data["initial"]),
        states=states,
        slots=tuple(dict(s) for s in slots if isinstance(s, dict)),
        source=source,
        template_of=str(data.get("template_of") or ""),
        schema_version=sv,
        handoffs=tuple(handoffs),
        consultation=consultation,
    ), []


def load_definition_from_json(text: str, source: str = "") -> tuple[Optional[SkillDefinition], list[str]]:
    try:
        data = json.loads(text)
    except ValueError as e:
        return None, [f"JSON 解析失败: {e}"]
    return parse_definition(data, source)


# ================================================================ workflow.v2（单文件流程声明）

WORKFLOW_SCHEMA_V2 = "workflow.v2"
ROOT_MACHINE = "run"
WAIT_USER_RESUMES = frozenset({"decision", "affirm"})
WAIT_USER_OTHERWISE = frozenset({"inject", "stay"})


@dataclass(frozen=True)
class FlowTransitionDef:
    """v2 状态转移：guards 按名字引用（引擎守卫库）；guard 为实例镜像机的
    声明式 DSL（仅 instance_machine 映射消费，见 registry.build_v2_definition）。"""

    event: str
    to: str
    guards: tuple[str, ...] = ()
    guard: Optional[dict] = None

    def to_dict(self) -> dict:
        d: dict = {"event": self.event, "to": self.to}
        if self.guards:
            d["guards"] = list(self.guards)
        if self.guard is not None:
            d["guard"] = self.guard
        return d


@dataclass(frozen=True)
class WaitUserDef:
    """停靠点：状态进入后向用户提问并暂停；恢复语义由声明决定。"""

    resume: str = "decision"
    message: str = ""
    options: tuple[str, ...] = ()
    affirmative: tuple[str, ...] = ()
    affirmative_command: str = ""
    otherwise: str = "inject"
    otherwise_command: str = ""

    def to_dict(self) -> dict:
        d: dict = {"resume": self.resume, "message": self.message}
        if self.options:
            d["options"] = list(self.options)
        if self.affirmative:
            d["affirmative"] = list(self.affirmative)
        if self.affirmative_command:
            d["affirmative_command"] = self.affirmative_command
        d["otherwise"] = self.otherwise
        if self.otherwise_command:
            d["otherwise_command"] = self.otherwise_command
        return d


@dataclass(frozen=True)
class PauseAfterDef:
    """软停靠：到达后推送消息并暂停，用户任意回复即继续。"""

    message: str = ""

    def to_dict(self) -> dict:
        return {"message": self.message}


@dataclass(frozen=True)
class MachineStateDef:
    name: str
    final: bool = False
    transient: bool = False
    role: str = ""
    stage: str = ""
    prompt: str = ""
    command: str = ""
    machine: str = ""
    on_no_instance: str = ""
    on_all_verified: str = ""
    wait_user: Optional[WaitUserDef] = None
    pause_after: Optional[PauseAfterDef] = None
    transitions: tuple[FlowTransitionDef, ...] = ()

    def to_dict(self) -> dict:
        d: dict = {"name": self.name}
        if self.final:
            d["final"] = True
        if self.transient:
            d["transient"] = True
        for k in ("role", "stage", "prompt", "command", "machine",
                  "on_no_instance", "on_all_verified"):
            v = getattr(self, k)
            if v:
                d[k] = v
        if self.wait_user is not None:
            d["wait_user"] = self.wait_user.to_dict()
        if self.pause_after is not None:
            d["pause_after"] = self.pause_after.to_dict()
        if self.transitions:
            d["allowed_transitions"] = [t.to_dict() for t in self.transitions]
        return d


@dataclass(frozen=True)
class MachineDef:
    name: str
    initial: str
    states: dict[str, MachineStateDef]

    def to_dict(self) -> dict:
        return {"name": self.name, "initial": self.initial,
                "states": {n: s.to_dict() for n, s in self.states.items()}}


@dataclass(frozen=True)
class DrivingDef:
    max_actions_per_turn: int = 0
    stop_at: tuple[str, ...] = ()

    def to_dict(self) -> dict:
        return {"max_actions_per_turn": self.max_actions_per_turn,
                "stop_at": list(self.stop_at)}


@dataclass(frozen=True)
class WorkflowV2Def:
    """workflow.v2：完整流程声明（状态机/事件/驱动/停靠），引擎只执行。"""

    schema_version: str
    machines: dict[str, MachineDef]
    events: dict[str, str]
    labels: dict[str, str]
    driving: DrivingDef
    prompts: dict[str, str]
    instance_machine: str = ""
    handoffs: tuple[HandoffDef, ...] = ()
    consultation: Optional[ConsultationDef] = None
    slots: tuple[dict, ...] = ()

    @property
    def root(self) -> MachineDef:
        return self.machines[ROOT_MACHINE]

    def machine_states(self, machine: str) -> dict[str, MachineStateDef]:
        m = self.machines.get(machine)
        if m is None:
            raise KeyError(f"未声明状态机 {machine!r}")
        return m.states

    def to_summary(self) -> dict:
        return {
            "schema_version": self.schema_version,
            "machines": {n: m.to_dict() for n, m in self.machines.items()},
            "events": dict(self.events),
            "labels": dict(self.labels),
            "driving": self.driving.to_dict(),
            "instance_machine": self.instance_machine,
        }


def parse_prompt_sections(body: str) -> dict[str, str]:
    """从 SKILL.md 正文提取具名提示词小节：## prompt:<name> 到下一个 ## 标题。"""
    prompts: dict[str, str] = {}
    current: Optional[str] = None
    buf: list[str] = []
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("## "):
            if current is not None:
                prompts[current] = "\n".join(buf).strip()
            current = None
            buf = []
            if stripped.startswith("## prompt:"):
                name = stripped[len("## prompt:"):].strip()
                if name:
                    current = name
                    continue
        if current is not None:
            buf.append(line)
    if current is not None:
        prompts[current] = "\n".join(buf).strip()
    return prompts


def validate_flow_body(body: str) -> list[str]:
    """协作流程型技能正文存在性校验（规范第 8 节第 7 条）。

    要求正文包含「停靠与推进」「角色与验收规则」小节；内容语义由作者保证，
    此处只做小节存在性检查（fail-closed）。
    """
    errors: list[str] = []
    required = ("停靠与推进", "角色与验收规则")
    for sec in required:
        if sec not in body:
            errors.append(f"正文缺少「{sec}」小节")
    return errors


def _parse_v2_transitions(sname: str, raw: Any, errors: list[str]) -> tuple[FlowTransitionDef, ...]:
    out: list[FlowTransitionDef] = []
    if raw is None:
        return ()
    if not isinstance(raw, list):
        errors.append(f"machines 状态 {sname}: allowed_transitions 必须是数组")
        return ()
    for i, t in enumerate(raw):
        if not isinstance(t, dict) or not str(t.get("event") or "").strip() or not str(t.get("to") or "").strip():
            errors.append(f"machines 状态 {sname}.allowed_transitions[{i}]: 需要 event 与 to")
            continue
        guards_raw = t.get("guards") or []
        if not isinstance(guards_raw, list) or any(not str(g).strip() for g in guards_raw):
            errors.append(f"machines 状态 {sname}.allowed_transitions[{i}]: guards 必须是非空字符串数组")
            continue
        guard_dsl = t.get("guard")
        if guard_dsl is not None:
            _validate_guard_expr(
                guard_dsl, errors,
                f"machines 状态 {sname}.allowed_transitions[{i}].guard")
        out.append(FlowTransitionDef(
            event=str(t["event"]).strip(), to=str(t["to"]).strip(),
            guards=tuple(str(g).strip() for g in guards_raw),
            guard=guard_dsl if isinstance(guard_dsl, dict) else None))
    return tuple(out)


def _parse_wait_user(raw: Any, path: str, errors: list[str]) -> Optional[WaitUserDef]:
    if raw is None:
        return None
    if not isinstance(raw, dict):
        errors.append(f"{path}: wait_user 必须是映射")
        return None
    resume = str(raw.get("resume") or "decision").strip()
    if resume not in WAIT_USER_RESUMES:
        errors.append(f"{path}: wait_user.resume {resume!r} 不支持（{sorted(WAIT_USER_RESUMES)}）")
        resume = "decision"
    otherwise = str(raw.get("otherwise") or "inject").strip()
    if otherwise not in WAIT_USER_OTHERWISE:
        errors.append(f"{path}: wait_user.otherwise {otherwise!r} 不支持（{sorted(WAIT_USER_OTHERWISE)}）")
        otherwise = "inject"
    otherwise_command = str(raw.get("otherwise_command") or "").strip()
    if otherwise_command and otherwise != "inject":
        errors.append(f"{path}: wait_user.otherwise_command 仅在 otherwise=inject 时有效")
        otherwise_command = ""
    affirm = raw.get("affirmative") or []
    if not isinstance(affirm, list) or any(not str(a).strip() for a in affirm):
        errors.append(f"{path}: wait_user.affirmative 必须是非空字符串数组")
        affirm = []
    opts = raw.get("options") or []
    if not isinstance(opts, list) or any(not str(o).strip() for o in opts):
        errors.append(f"{path}: wait_user.options 必须是非空字符串数组")
        opts = []
    return WaitUserDef(
        resume=resume, message=str(raw.get("message") or ""),
        options=tuple(str(o).strip() for o in opts if str(o).strip()),
        affirmative=tuple(str(a).strip() for a in affirm if str(a).strip()),
        affirmative_command=str(raw.get("affirmative_command") or "").strip(),
        otherwise=otherwise, otherwise_command=otherwise_command)


def parse_workflow_v2(data: Any, prompts: dict[str, str],
                      errors: list[str]) -> Optional[WorkflowV2Def]:
    """解析 workflow.v2 声明。结构错误追加进 errors 并返回 None（fail-closed）。"""
    if not isinstance(data, dict):
        errors.append("workflow: 必须是映射")
        return None
    sv = str(data.get("schema_version") or "").strip()
    if sv != WORKFLOW_SCHEMA_V2:
        errors.append(f"workflow.schema_version {sv!r} 未知（支持 {WORKFLOW_SCHEMA_V2!r}）")
        return None
    machines_raw = data.get("machines")
    if not isinstance(machines_raw, dict) or ROOT_MACHINE not in machines_raw:
        errors.append(f"workflow.machines: 必须是映射且包含根状态机 {ROOT_MACHINE!r}")
        return None
    machines: dict[str, MachineDef] = {}
    for mname, mraw in machines_raw.items():
        mname = str(mname).strip()
        if not mname or not isinstance(mraw, dict):
            errors.append(f"machines.{mname}: 必须是映射")
            continue
        states_raw = mraw.get("states")
        if not isinstance(states_raw, dict) or not states_raw:
            errors.append(f"machines.{mname}.states: 必须是包含至少一个状态的映射")
            continue
        states: dict[str, MachineStateDef] = {}
        finals = 0
        for sname, sraw in states_raw.items():
            sname = str(sname).strip()
            if not sname or not isinstance(sraw, dict):
                errors.append(f"machines.{mname}.states.{sname}: 必须是映射")
                continue
            final = bool(sraw.get("final", False))
            transient = bool(sraw.get("transient", False))
            role = str(sraw.get("role") or "").strip()
            stage = str(sraw.get("stage") or "").strip()
            prompt = str(sraw.get("prompt") or "").strip()
            command = str(sraw.get("command") or "").strip()
            machine = str(sraw.get("machine") or "").strip()
            on_no_instance = str(sraw.get("on_no_instance") or "").strip()
            on_all_verified = str(sraw.get("on_all_verified") or "").strip()
            wait_user = _parse_wait_user(sraw.get("wait_user"),
                                         f"machines.{mname}.states.{sname}", errors)
            pause_raw = sraw.get("pause_after")
            pause_after = None
            if pause_raw is not None:
                if isinstance(pause_raw, dict):
                    pause_after = PauseAfterDef(message=str(pause_raw.get("message") or ""))
                elif isinstance(pause_raw, str):
                    pause_after = PauseAfterDef(message=pause_raw)
                else:
                    errors.append(f"machines.{mname}.states.{sname}: pause_after 必须是映射或字符串")
            capabilities = [bool(c) for c in (role, command, machine)]
            if sum(capabilities) > 1:
                errors.append(f"machines.{mname}.states.{sname}: role/command/machine 只能声明其一")
            if role and not prompt:
                errors.append(f"machines.{mname}.states.{sname}: 声明 role 时必须同时声明 prompt")
            if prompt and not role:
                errors.append(f"machines.{mname}.states.{sname}: 声明 prompt 时必须同时声明 role")
            if not final and not transient and not any(capabilities) and wait_user is None and pause_after is None:
                errors.append(f"machines.{mname}.states.{sname}: 非终态缺少 role/command/machine/wait_user/pause_after 之一")
            if final and any(capabilities):
                errors.append(f"machines.{mname}.states.{sname}: 终态不得声明 role/command/machine")
            if wait_user is not None and wait_user.resume == "affirm" and not wait_user.affirmative_command:
                errors.append(f"machines.{mname}.states.{sname}: wait_user.resume=affirm 需要 affirmative_command")
            transitions = _parse_v2_transitions(sname, sraw.get("allowed_transitions"), errors)
            if final:
                finals += 1
            states[sname] = MachineStateDef(
                name=sname, final=final, transient=transient, role=role, stage=stage,
                prompt=prompt, command=command, machine=machine,
                on_no_instance=on_no_instance, on_all_verified=on_all_verified,
                wait_user=wait_user, pause_after=pause_after, transitions=transitions)
        if mname in machines:
            errors.append(f"machines: 重复状态机 {mname!r}")
            continue
        initial = str(mraw.get("initial") or "").strip()
        if initial not in states:
            errors.append(f"machines.{mname}: initial {initial!r} 不在 states 中")
        if finals < 1:
            errors.append(f"machines.{mname}: 至少需要一个 final 状态")
        for sname, sdef in states.items():
            for t in sdef.transitions:
                if t.to not in states and t.to != "__RESUME__":
                    errors.append(f"machines.{mname}.states.{sname}: 转移目标 {t.to!r} 不存在")
        machines[mname] = MachineDef(name=mname, initial=initial, states=states)
    if errors:
        return None
    events_raw = data.get("events") or {}
    if not isinstance(events_raw, dict):
        errors.append("workflow.events: 必须是映射")
        events_raw = {}
    events: dict[str, str] = {}
    labels: dict[str, str] = {}
    for action, edef in events_raw.items():
        action = str(action).strip()
        if isinstance(edef, str):
            events[action] = edef.strip()
            continue
        if not isinstance(edef, dict) or not str(edef.get("command") or "").strip():
            errors.append(f"events.{action}: 需要 command")
            continue
        events[action] = str(edef["command"]).strip()
        label = str(edef.get("label") or "").strip()
        if label:
            labels[action] = label
    driving_raw = data.get("driving") or {}
    if not isinstance(driving_raw, dict):
        errors.append("workflow.driving: 必须是映射")
        driving_raw = {}
    max_actions = driving_raw.get("max_actions_per_turn", 0)
    if not isinstance(max_actions, int) or isinstance(max_actions, bool) or max_actions < 0:
        errors.append("workflow.driving.max_actions_per_turn: 必须是非负整数（0=不设预算）")
        max_actions = 0
    stop_at_raw = driving_raw.get("stop_at") or []
    if not isinstance(stop_at_raw, list):
        errors.append("workflow.driving.stop_at: 必须是数组")
        stop_at_raw = []
    stop_at = tuple(str(s).strip() for s in stop_at_raw if str(s).strip())
    root_states = machines.get(ROOT_MACHINE).states if ROOT_MACHINE in machines else {}
    for s in stop_at:
        if s not in root_states:
            errors.append(f"workflow.driving.stop_at: 状态 {s!r} 不在根状态机中")
            continue
        sd = root_states[s]
        if not (sd.final or sd.wait_user is not None or sd.pause_after is not None):
            errors.append(f"workflow.driving.stop_at: 状态 {s!r} 无 wait_user/pause_after/final，无法停靠")
    instance_machine = str(data.get("instance_machine") or "").strip()
    if instance_machine and instance_machine not in machines:
        errors.append(f"workflow.instance_machine {instance_machine!r} 不在 machines 中")
        instance_machine = ""
    handoffs_raw = data.get("handoffs") or []
    handoffs: list[HandoffDef] = []
    if isinstance(handoffs_raw, list):
        for i, h in enumerate(handoffs_raw):
            if not isinstance(h, dict):
                errors.append(f"workflow.handoffs[{i}]: 必须是对象")
                continue
            missing = [k for k in ("from", "to", "stage", "type")
                       if not str(h.get(k) or "").strip()]
            if missing:
                errors.append(f"workflow.handoffs[{i}]: 缺少必填字段 {missing}")
                continue
            req = h.get("required") or []
            if not isinstance(req, list) or any(not str(r).strip() for r in req):
                errors.append(f"workflow.handoffs[{i}].required: 必须是非空字符串数组")
                continue
            handoffs.append(HandoffDef(
                from_role=str(h["from"]).strip(), to_role=str(h["to"]).strip(),
                stage=str(h["stage"]).strip(), type=str(h["type"]).strip(),
                required=tuple(str(r).strip() for r in req)))
    else:
        errors.append("workflow.handoffs: 必须是数组")
    consultation: Optional[ConsultationDef] = None
    cons_raw = data.get("consultation")
    if cons_raw is not None:
        if not isinstance(cons_raw, dict):
            errors.append("workflow.consultation: 必须是对象")
        else:
            enabled = bool(cons_raw.get("enabled", False))
            allowed = cons_raw.get("allowed_roles") or []
            if not isinstance(allowed, list) or any(not str(r).strip() for r in allowed):
                errors.append("workflow.consultation.allowed_roles: 必须是非空字符串数组")
                allowed = []
            answer_role = str(cons_raw.get("answer_role") or "").strip()
            ret = str(cons_raw.get("return") or "caller_context").strip()
            if ret not in CONSULTATION_RETURNS:
                errors.append(f"workflow.consultation.return {ret!r} 不支持")
            max_depth = cons_raw.get("max_depth", 1)
            if not isinstance(max_depth, int) or isinstance(max_depth, bool) or max_depth < 1:
                errors.append("workflow.consultation.max_depth: 必须是 ≥1 的整数")
                max_depth = 1
            timeout = cons_raw.get("timeout_seconds", 0)
            if not isinstance(timeout, int) or isinstance(timeout, bool) or timeout < 0:
                errors.append("workflow.consultation.timeout_seconds: 必须是非负整数")
                timeout = 0
            if enabled and not answer_role:
                errors.append("workflow.consultation.enabled 为 true 时 answer_role 必填")
            consultation = ConsultationDef(
                enabled=enabled,
                allowed_roles=tuple(str(r).strip() for r in allowed if str(r).strip()),
                answer_role=answer_role, return_context=ret,
                max_depth=max_depth, timeout_seconds=timeout)
    slots_raw = data.get("slots") or []
    if not isinstance(slots_raw, list):
        errors.append("workflow.slots: 必须是数组")
        slots_raw = []
    slots = tuple(dict(s) for s in slots_raw if isinstance(s, dict))
    for sname, sdef in root_states.items():
        if sdef.prompt and sdef.prompt not in prompts:
            errors.append(f"状态 {sname}: prompt {sdef.prompt!r} 未在 SKILL.md 正文声明（## prompt:{sdef.prompt}）")
    if errors:
        return None
    return WorkflowV2Def(
        schema_version=sv, machines=machines, events=events, labels=labels,
        driving=DrivingDef(max_actions_per_turn=max_actions, stop_at=stop_at),
        prompts=dict(prompts), instance_machine=instance_machine,
        handoffs=tuple(handoffs),
        consultation=consultation, slots=slots)
