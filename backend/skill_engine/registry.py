"""skill_engine/registry.py — SkillRegistry：加载/校验/查询（§4.1 + §13.1 标准包，逐个失败关闭）。

Skill Package Runtime v1 扩展：SKILL.md front matter（触发词/角色/阶段/上下文）
与 workflow.json（handoffs/consultation）合并进定义；角色/阶段/交接交叉校验
fail-closed；跨技能触发词冲突经 trigger_conflicts() 检出（冲突词不进匹配索引）。
"""

from __future__ import annotations

import glob
import logging
import os
from dataclasses import replace
from typing import Optional

from backend.skill_engine.definition import (
    DEFAULT_ROLE,
    SkillDefinition,
    ROOT_MACHINE,
    StateDef,
    TransitionDef,
    WorkflowV2Def,
    normalize_trigger,
    normalize_package_meta,
    parse_skill_front_matter,
    parse_prompt_sections,
    parse_workflow_v2,
    load_definition_from_json,
    make_normal_skill,
    parse_definition,
    validate_flow_body,
)
from backend.skill_engine.template import validate_template_narrowing

logger = logging.getLogger(__name__)


def _resource_entries(package_dir: str, sub: str, errors: list[str],
                      seen: set[str]) -> list[str]:
    """索引 references/ 或 scripts/ 下的资源（§13.1），执行路径安全校验。"""
    entries: list[str] = []
    base = os.path.join(package_dir, sub)
    if not os.path.isdir(base):
        return entries
    real_base = os.path.realpath(base)
    for dirpath, dirnames, filenames in sorted(os.walk(base)):
        for dname in sorted(dirnames):
            d_full = os.path.join(dirpath, dname)
            d_real = os.path.realpath(d_full)
            if not (d_real == real_base or d_real.startswith(real_base + os.sep)):
                errors.append(f"子目录越出包目录（拒绝）: {d_full}")
                dirnames.remove(dname)  # 不下钻越界目录（符号链接/目录联接）
        for fname in sorted(filenames):
            full = os.path.join(dirpath, fname)
            real = os.path.realpath(full)
            if not (real == real_base or real.startswith(real_base + os.sep)):
                errors.append(f"资源越出包目录（拒绝）: {full}")
                continue
            rel = os.path.relpath(full, package_dir).replace("\\", "/")
            if rel in seen:
                errors.append(f"资源名重复: {rel}")
                continue
            seen.add(rel)
            entries.append(rel)
    return entries


def _load_workflow_json(package_dir: str, skill_id: str,
                        errors: list[str]) -> Optional[SkillDefinition]:
    """读取包内 workflow.json（可选）：存在则解析为状态机定义。"""
    wf_path = os.path.join(package_dir, "workflow.json")
    if not os.path.isfile(wf_path):
        return None
    try:
        with open(wf_path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError as e:
        errors.append(f"workflow.json 读取失败: {e}")
        return None
    definition, errs = load_definition_from_json(text, source=wf_path)
    if definition is None:
        errors.extend(errs)
        return None
    if definition.skill_id != skill_id:
        errors.append(f"workflow.json 定义 id {definition.skill_id!r} "
                      f"与包目录名 {skill_id!r} 不一致")
        return None
    return definition


def cross_validate_meta(definition: SkillDefinition, meta_fields: dict) -> list[str]:
    """workflow.json 的 handoffs/consultation/state.stage 对照 front matter 交叉校验。"""
    errors: list[str] = []
    roles: dict = meta_fields.get("roles") or {}
    stages: dict = meta_fields.get("stages") or {}
    state_names = set(definition.states)
    for sname, sdef in definition.states.items():
        st = sdef.stage
        if st and st != sname and st not in stages:
            errors.append(f"states.{sname}.stage {st!r} 未在 front matter stages 中声明")
    for h in definition.handoffs:
        tag = f"handoffs[{h.type}]"
        if roles:
            if h.from_role not in roles:
                errors.append(f"{tag}: from 角色 {h.from_role!r} 未在 roles 中声明")
            if h.to_role not in roles:
                errors.append(f"{tag}: to 角色 {h.to_role!r} 未在 roles 中声明")
        elif h.from_role != DEFAULT_ROLE or h.to_role != DEFAULT_ROLE:
            errors.append(f"{tag}: 包未声明 roles，仅允许角色 {DEFAULT_ROLE!r}")
        if h.stage not in stages and h.stage not in state_names:
            errors.append(f"{tag}: stage {h.stage!r} 既非声明阶段也非状态名")
    cons = definition.consultation
    if cons is not None and cons.enabled:
        if roles:
            for r in cons.allowed_roles:
                if r not in roles:
                    errors.append(f"consultation.allowed_roles 角色 {r!r} 未在 roles 中声明")
            if cons.answer_role and cons.answer_role not in roles:
                errors.append(f"consultation.answer_role {cons.answer_role!r} 未在 roles 中声明")
        elif any(r != DEFAULT_ROLE for r in cons.allowed_roles) or (
                cons.answer_role and cons.answer_role != DEFAULT_ROLE):
            errors.append(f"consultation: 包未声明 roles，仅允许角色 {DEFAULT_ROLE!r}")
    return errors


def build_v2_definition(skill_id: str, name: str, version: str, description: str,
                        wf: WorkflowV2Def, meta_fields: dict,
                        package_dir: str = "",
                        resources: tuple[str, ...] = ()) -> SkillDefinition:
    """workflow.v2 单文件定义：实例镜像机映射为 v1 states（兼容既有消费者）。

    实例状态机默认取根机；声明 instance_machine 时改用该机（协作包取
    work_package 镜像机，保持工作包级实例转移语义不变）。

    实例生命周期：镜像机终态（工作包 VERIFIED 等）置 done；下一工作包由
    ensure_executable 重启新实例；跨轮停靠续跑由聊天入口按 run 绑定复活
    done 实例（skill_turn._revive_done_instance）。
    """
    im = wf.machines.get(wf.instance_machine) if wf.instance_machine else None
    machine = im if im is not None else wf.machines[ROOT_MACHINE]
    states = {
        sname: StateDef(
            name=sname, final=sdef.final,
            transitions=tuple(TransitionDef(to=t.to, guard=t.guard)
                              for t in sdef.transitions),
            stage=sdef.stage)
        for sname, sdef in machine.states.items()
    }
    return SkillDefinition(
        skill_id=skill_id, name=name, version=version, description=description,
        initial=machine.initial, states=states, slots=wf.slots,
        source=package_dir, kind="state_machine", package_dir=package_dir,
        resources=tuple(resources), schema_version=meta_fields["schema_version"],
        triggers=meta_fields["triggers"], default_role=meta_fields["default_role"],
        default_context=meta_fields["default_context"], roles=meta_fields["roles"],
        stages=meta_fields["stages"], handoffs=wf.handoffs,
        consultation=wf.consultation, turn_handler=meta_fields["turn_handler"],
        workflow=wf, flow=meta_fields.get("flow", ()),
        final_accept=meta_fields.get("final_accept"))


def _apply_meta(definition: SkillDefinition, meta_fields: dict,
                **extra: object) -> SkillDefinition:
    """把规范化 front matter 字段合并进定义（front matter 是角色/阶段/触发词权威）。"""
    return replace(
        definition,
        schema_version=str(extra.pop("schema_version", "") or meta_fields["schema_version"]),
        triggers=meta_fields["triggers"],
        default_role=meta_fields["default_role"],
        default_context=meta_fields["default_context"],
        roles=meta_fields["roles"],
        stages=meta_fields["stages"],
        turn_handler=meta_fields["turn_handler"],
        flow=meta_fields.get("flow", ()),
        final_accept=meta_fields.get("final_accept"),
        **extra,
    )


class SkillRegistry:
    """扫描 skills/ 根级 *.json（legacy）与标准目录包 skills/<id>/（§13.1）。

    - 目录包含 SKILL.md 才视为包；有 workflow.json → 状态机 Skill；
      无 → 普通方法型 Skill（不创建状态机实例）；
    - references/ scripts/ 资源建立索引（路径安全：拒绝越界/绝对/穿越/重复）；
    - 同 ID 双来源冲突 fail-closed（记录错误且不注册任一来源）。
    """

    def __init__(self, root_dir: Optional[str] = None) -> None:
        self.root_dir = root_dir
        self._defs: dict[str, SkillDefinition] = {}
        self._errors: dict[str, list[str]] = {}
        self._sources: dict[str, str] = {}
        self._origins: dict[str, str] = {}

    def load(self, path: Optional[str] = None,
             origin: str = "builtin") -> dict[str, list[str]]:
        """扫描目录：根级 JSON + 目录包；返回本次加载的错误映射。

        origin 标记来源（builtin/user）；多目录依次 load 时同 ID 冲突仍 fail-closed。
        """
        scan_path = path or self.root_dir
        if not scan_path:
            return {"_registry": ["未配置技能定义目录"]}
        if not os.path.isdir(scan_path):
            return {"_registry": [f"技能定义目录不存在: {scan_path}"]}
        errors: dict[str, list[str]] = {}
        pending_templates: list[SkillDefinition] = []

        if origin == "user":
            try:
                from backend.skill_engine.autorepair import repair_user_packages

                repairs = repair_user_packages(scan_path)
                for sid, acts in repairs.items():
                    logger.info("skill autorepair %s: %s", sid, "；".join(acts))
            except Exception:
                logger.exception("skill autorepair 预处理失败")

        # 1) 目录包优先扫描（先注册，避免被同 ID 根级 JSON 顶替后错误残留）
        for entry in sorted(os.listdir(scan_path)):
            pkg_dir = os.path.join(scan_path, entry)
            if not os.path.isdir(pkg_dir):
                continue
            if not os.path.isfile(os.path.join(pkg_dir, "SKILL.md")):
                continue  # 非标准包目录（如源码夹带）忽略
            item_errors: list[str] = []
            skill_id = entry
            definition = _load_workflow_json(pkg_dir, skill_id, item_errors)
            description = ""
            resources: list[str] = []
            name, version = skill_id, "1.0"
            parsed_h1 = False
            meta: dict = {}
            meta_fields: dict = {}
            try:
                with open(os.path.join(pkg_dir, "SKILL.md"), encoding="utf-8") as fh:
                    md_text = fh.read()
                meta, md_body, fm_errors = parse_skill_front_matter(md_text)
                item_errors.extend(fm_errors)
                for line in md_body.splitlines()[:20]:
                    if line.startswith("# ") and not parsed_h1:
                        name = line[2:].strip() or skill_id
                        parsed_h1 = True
                    if line.lower().startswith("version:"):
                        version = line.split(":", 1)[1].strip() or version
                    if line.startswith("> ") and not description:
                        description = line[2:].strip()
            except OSError as e:
                item_errors.append(f"SKILL.md 读取失败: {e}")
            seen: set[str] = set()
            resources.extend(_resource_entries(pkg_dir, "references", item_errors, seen))
            resources.extend(_resource_entries(pkg_dir, "scripts", item_errors, seen))
            if not item_errors:
                meta_fields = normalize_package_meta(meta, item_errors)
            if not item_errors and meta_fields.get("flow"):
                item_errors.extend(validate_flow_body(md_body))
            wf_raw = meta.get("workflow")
            if wf_raw is not None and definition is not None:
                item_errors.append("单文件 workflow.v2 包不得同时携带 workflow.json（fail-closed）")
            if not item_errors and wf_raw is not None:
                from backend.skill_engine.definition import StateDef, TransitionDef

                wf = parse_workflow_v2(
                    wf_raw, parse_prompt_sections(md_body), item_errors)
                if wf is not None:
                    definition = build_v2_definition(
                        skill_id, name, version, description, wf, meta_fields,
                        package_dir=pkg_dir, resources=tuple(resources))
            if item_errors:
                errors[skill_id] = item_errors
                self._errors[skill_id] = item_errors
                self._defs.pop(skill_id, None)
                continue
            if definition is None:
                definition = make_normal_skill(
                    skill_id, name, version, description,
                    source=pkg_dir, package_dir=pkg_dir,
                    resources=tuple(resources))
                definition = _apply_meta(definition, meta_fields)
            else:
                item_errors.extend(cross_validate_meta(definition, meta_fields))
                if item_errors:
                    errors[skill_id] = item_errors
                    self._errors[skill_id] = item_errors
                    self._defs.pop(skill_id, None)
                    continue
                definition = _apply_meta(
                    definition, meta_fields,
                    source=pkg_dir, package_dir=pkg_dir,
                    resources=tuple(resources))
            if definition.kind == "state_machine" and definition.template_of:
                pending_templates.append(definition)  # 两遍加载：注册完再校验
                continue
            if not self._register_fail_closed(definition, errors, origin=origin):
                continue

        # 2) 根级 *.json（legacy 兼容）
        pattern = os.path.join(scan_path, "*.json")
        for f in sorted(glob.glob(pattern)):
            skill_id = os.path.splitext(os.path.basename(f))[0]
            try:
                with open(f, encoding="utf-8") as fh:
                    text = fh.read()
            except OSError as e:
                errors[skill_id] = [f"读取失败: {e}"]
                continue
            definition, errs = load_definition_from_json(text, source=f)
            if definition is None:
                errors[skill_id] = errs
                self._errors[skill_id] = errs
                continue
            if definition.kind == "state_machine" and definition.template_of:
                pending_templates.append(definition)
                continue
            if not self._register_fail_closed(definition, errors, origin=origin):
                continue

        # 3) 模板收窄校验（阶段 8）：全部包注册完成后统一对照基定义校验，
        #    违规 fail-closed（拒绝注册模板并记录错误）。
        for tpl in pending_templates:
            base = self._defs.get(tpl.template_of)
            if base is None:
                errs = [f"template_of 基 Skill {tpl.template_of!r} 未注册（fail-closed）"]
            else:
                errs = validate_template_narrowing(tpl, base)
            if errs:
                errors[tpl.skill_id] = errs
                self._errors[tpl.skill_id] = errs
                self._defs.pop(tpl.skill_id, None)
                continue
            if not self._register_fail_closed(tpl, errors, origin=origin):
                continue
        return errors

    def _register_fail_closed(self, definition: SkillDefinition,
                              errors: dict[str, list[str]],
                              origin: str = "builtin") -> bool:
        """同 ID 双来源 fail-closed：已有注册或已有错误 → 冲突，两来源均不注册。"""
        conflict: list[str] = []
        if definition.skill_id in self._defs:
            conflict.append(f"重复 ID {definition.skill_id!r}：已注册来源 "
                            f"{self._sources.get(definition.skill_id, '')!r}，"
                            f"与本次来源 {definition.source!r} 冲突（fail-closed）")
        if definition.skill_id in self._errors:
            conflict.append(f"重复 ID {definition.skill_id!r}：先前来源已失败关闭")
        if conflict:
            errors[definition.skill_id] = conflict
            self._errors[definition.skill_id] = conflict
            self._defs.pop(definition.skill_id, None)
            return False
        self._register(definition, source=definition.source)
        self._origins[definition.skill_id] = origin
        self._errors.pop(definition.skill_id, None)
        return True

    def register(self, data: dict, source: str = "",
                 origin: str = "builtin") -> tuple[Optional[SkillDefinition], list[str]]:
        definition, errs = parse_definition(data, source=source)
        if definition is None:
            skill_id = str(data.get("id") or "<unknown>")
            self._errors[skill_id] = errs
            return None, errs
        self._register(definition, source=source)
        self._origins[definition.skill_id] = origin
        self._errors.pop(definition.skill_id, None)
        return definition, []

    def _register(self, definition: SkillDefinition, source: str = "") -> None:
        self._defs[definition.skill_id] = definition
        self._sources[definition.skill_id] = source or definition.source

    def origin(self, skill_id: str) -> str:
        """技能来源（builtin/user）；未注册返回空串。"""
        return self._origins.get(skill_id, "")

    def origins(self) -> dict[str, str]:
        return dict(self._origins)

    def remove(self, skill_id: str) -> None:
        """移除单个技能（删除用户技能包后调用）。"""
        self._defs.pop(skill_id, None)
        self._errors.pop(skill_id, None)
        self._sources.pop(skill_id, None)
        self._origins.pop(skill_id, None)

    def reset(self) -> None:
        """清空全部注册状态（重载前调用）。"""
        self._defs.clear()
        self._errors.clear()
        self._sources.clear()
        self._origins.clear()

    def get(self, skill_id: str) -> Optional[SkillDefinition]:
        return self._defs.get(skill_id)

    def list(self) -> list[SkillDefinition]:
        return list(self._defs.values())

    def errors(self) -> dict[str, list[str]]:
        return dict(self._errors)

    def trigger_conflicts(self) -> dict[str, list[str]]:
        """跨技能触发词冲突（规范化后同词映射多个 Skill）。

        返回 normalized_trigger -> [skill_id]；冲突词由调用方排除出匹配索引
        （fail-closed：全部冲突，不自动选择）。
        """
        seen: dict[str, list[str]] = {}
        for d in self._defs.values():
            for t in d.triggers:
                nt = normalize_trigger(t)
                if nt:
                    seen.setdefault(nt, []).append(d.skill_id)
        return {t: sorted(ids) for t, ids in sorted(seen.items()) if len(ids) > 1}

    def clear_errors(self, skill_id: Optional[str] = None) -> None:
        if skill_id is None:
            self._errors.clear()
        else:
            self._errors.pop(skill_id, None)
